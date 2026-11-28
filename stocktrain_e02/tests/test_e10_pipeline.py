"""G4 tests: E10 sau E02 trong daily_pipeline. Offline; không cần DB, không train, không ghi production.

python -B -m unittest discover -s stocktrain_e02/tests -p test_e10_pipeline.py -v
"""
from __future__ import annotations

import ast
import importlib.util
import logging
import sys
import types
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from stocktrain_e02 import config as cfg
from stocktrain_e02 import e10_pipeline as pipe
from stocktrain_e02.e10_service import (E10ArtifactError, E10PriceError, RESEARCH_STATUS)

PKG = Path(pipe.__file__).resolve().parent
SYMS = ('FPT', 'HPG', 'VCB', 'VNM', 'SSI')


class Conn:
    def __init__(self, kind, log):
        self.kind, self.closed, self.log = kind, False, log

    def close(self):
        self.closed = True
        self.log.append(('close', self.kind))


class Factory:
    """Mỗi lần gọi trả về connection mới; ghi nhận thứ tự mở/đóng."""
    def __init__(self, fail_on=None):
        self.conns, self.events, self.fail_on, self.calls = [], [], fail_on, 0

    def __call__(self):
        self.calls += 1
        if self.fail_on and self.calls in self.fail_on:
            raise RuntimeError('khong ket noi duoc')
        c = Conn('conn%d' % self.calls, self.events)
        self.conns.append(c)
        return c


def fake_result(symbol, stale=False, warnings=None):
    return dict(symbol=symbol, as_of='2026-10-21', horizon=5, model_name='HAR_OLS',
                predicted_volatility=0.0101, predicted_log_volatility=-4.59,
                research_status=RESEARCH_STATUS, is_stale=stale,
                warnings=list(warnings or []))


def make_svc(raise_for=None, stale_for=(), artifact_error=None):
    ns = types.SimpleNamespace()
    ns.E10ArtifactError, ns.E10PriceError = E10ArtifactError, E10PriceError
    ns.RESEARCH_STATUS = RESEARCH_STATUS
    ns.loaded = 0
    ns.artifact_path_from_environment = lambda: Path('x.json')

    def load_artifact(path):
        ns.loaded += 1
        if artifact_error:
            raise artifact_error
        return {'_verified_sha256': 'ok'}
    ns.load_artifact = load_artifact

    def predict(symbol, dates, closes, artifact, today=None):
        if raise_for and symbol in raise_for:
            raise E10PriceError(symbol + ': dữ liệu giá không hợp lệ')
        return fake_result(symbol, stale=symbol in stale_for)
    ns.predict = predict
    return ns


def make_repo(outcomes=None, rows=70, sources=('KBS',), save_raises=()):
    ns = types.SimpleNamespace()
    ns.E10RepositoryError = pipe.repo.E10RepositoryError
    ns.saved, ns.fetched = [], []
    outcomes = outcomes or {}

    def fetch_closes(conn, symbol, as_of, limit=200):
        ns.fetched.append((symbol, conn.kind, as_of))
        base = date(2026, 7, 1)
        n = rows if not isinstance(rows, dict) else rows.get(symbol, 70)
        return ([base + timedelta(days=i) for i in range(n)], [100 + i for i in range(n)],
                [sources[i % len(sources)] for i in range(n)])
    ns.fetch_closes = fetch_closes

    def save_prediction(conn, result):
        if result['symbol'] in save_raises:
            raise RuntimeError('loi ghi DB')
        ns.saved.append((result['symbol'], conn.kind, dict(result)))
        return outcomes.get(result['symbol'], {'status': 'inserted', 'id': 1})
    ns.save_prediction = save_prediction
    return ns


def run(svc_ns, repo_ns, factory, symbols=SYMS):
    with patch.object(pipe, 'svc', svc_ns), patch.object(pipe, 'repo', repo_ns):
        return pipe.run_e10_stage(symbols, factory, today=date(2026, 10, 21))


class ConfigFlagTests(unittest.TestCase):
    def test_default_off_and_strict_values(self):
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('E10_ENABLED', None)
            self.assertFalse(cfg._env_flag('E10_ENABLED', False))
        for v, want in (('true', True), ('TRUE', True), ('1', True), (' on ', True), ('yes', True),
                        ('false', False), ('0', False), ('', False), ('tru', False),
                        ('enabled', False), ('2', False)):
            with self.subTest(v=v), patch.dict('os.environ', {'E10_ENABLED': v}):
                self.assertIs(cfg._env_flag('E10_ENABLED', False), want)

    def test_module_constant_exists_and_is_bool(self):
        self.assertIsInstance(cfg.E10_ENABLED, bool)


class StageTests(unittest.TestCase):
    def test_all_ok_two_separate_connections_per_symbol_all_closed(self):
        f, r, s = Factory(), make_repo(), make_svc()
        out = run(s, r, f)
        self.assertEqual(out['counts']['inserted'], 5)
        self.assertEqual(s.loaded, 1)
        self.assertEqual(len(f.conns), 10)
        self.assertTrue(all(c.closed for c in f.conns))
        for sym in SYMS:
            reader = [k for (x, k, _) in r.fetched if x == sym][0]
            writer = [k for (x, k, _) in r.saved if x == sym][0]
            self.assertNotEqual(reader, writer)
        self.assertEqual(out['research_status'], 'dev_pass_unconfirmed')

    def test_rerun_unchanged_and_conflict_keep_original_no_raise(self):
        r = make_repo(outcomes={'FPT': {'status': 'unchanged', 'id': 1},
                                'VNM': {'status': 'conflict', 'id': 2, 'differing_fields': ['source_sha256']}})
        with self.assertLogs('stocktrain.daily.e10', 'WARNING') as logs:
            out = run(make_svc(), r, Factory())
        self.assertEqual((out['counts']['unchanged'], out['counts']['conflict'], out['counts']['inserted']), (1, 1, 3))
        self.assertTrue(any('giữ bản đầu' in m for m in logs.output))

    def test_one_symbol_predict_fails_others_continue(self):
        f = Factory()
        with self.assertLogs('stocktrain.daily.e10', 'ERROR') as logs:
            out = run(make_svc(raise_for=('VCB',)), make_repo(), f)
        self.assertEqual(out['symbols']['VCB'], 'failed')
        self.assertEqual(out['counts']['failed'], 1)
        self.assertEqual(out['counts']['inserted'], 4)
        self.assertTrue(any('E10 FAILED VCB' in m for m in logs.output))
        self.assertTrue(all(c.closed for c in f.conns))

    def test_save_error_is_contained_and_connection_closed(self):
        f = Factory()
        out = run(make_svc(), make_repo(save_raises=('HPG',)), f)
        self.assertEqual((out['symbols']['HPG'], out['counts']['failed']), ('failed', 1))
        self.assertTrue(all(c.closed for c in f.conns))

    def test_all_symbols_fail_still_no_exception(self):
        out = run(make_svc(raise_for=SYMS), make_repo(), Factory())
        self.assertEqual(out['counts']['failed'], 5)

    def test_connection_factory_failure_per_symbol(self):
        out = run(make_svc(), make_repo(), Factory(fail_on={1}))
        self.assertEqual(out['symbols']['FPT'], 'failed')
        self.assertEqual(out['counts']['inserted'], 4)

    def test_db_error_text_is_not_logged(self):
        class Boom(Exception):
            pgcode = '08006'
        r = make_repo()

        def bad(conn, symbol, as_of, limit=200):
            raise Boom('host=secret.example password=hunter2')
        r.fetch_closes = bad
        with self.assertLogs('stocktrain.daily.e10', 'ERROR') as logs:
            run(make_svc(), r, Factory(), symbols=('FPT',))
        text = '\n'.join(logs.output)
        self.assertNotIn('hunter2', text)
        self.assertNotIn('secret.example', text)
        self.assertIn('08006', text)

    def test_missing_or_bad_artifact_skips_everything_no_connection(self):
        for err in (E10ArtifactError('Artifact or SHA-256 sidecar is missing'),
                    E10ArtifactError('Artifact SHA-256 does not match pinned approved digest')):
            with self.subTest(err=str(err)):
                f = Factory()
                with self.assertLogs('stocktrain.daily.e10', 'ERROR') as logs:
                    out = run(make_svc(artifact_error=err), make_repo(), f)
                self.assertFalse(out['artifact_loaded'])
                self.assertEqual(f.calls, 0)
                self.assertEqual(set(out['symbols'].values()), {'skipped'})
                self.assertTrue(any('E10 FAILED' in m for m in logs.output))

    def test_stale_is_not_written_and_no_write_connection(self):
        f, r = Factory(), make_repo()
        out = run(make_svc(stale_for=('SSI',)), r, f)
        self.assertEqual((out['symbols']['SSI'], out['counts']['stale']), ('stale', 1))
        self.assertNotIn('SSI', [x for (x, _, _) in r.saved])
        self.assertEqual(len(f.conns), 9)

    def test_insufficient_history_fails_without_write(self):
        r = make_repo(rows={'FPT': 30})
        out = run(make_svc(), r, Factory())
        self.assertEqual(out['symbols']['FPT'], 'failed')
        self.assertNotIn('FPT', [x for (x, _, _) in r.saved])

    def test_mixed_price_sources_warning_passed_to_repository(self):
        r = make_repo(sources=('KBS', None))
        run(make_svc(), r, Factory(), symbols=('FPT',))
        saved = r.saved[0][2]
        self.assertEqual(saved['price_sources'], ['KBS', None])
        self.assertEqual(saved['warnings'][0]['code'], 'MIXED_PRICE_SOURCES')

    def test_log_wording_never_calls_volatility_a_return(self):
        with self.assertLogs('stocktrain.daily.e10', 'INFO') as logs:
            run(make_svc(), make_repo(), Factory(), symbols=('FPT',))
        text = '\n'.join(logs.output)
        self.assertNotIn('predicted_return', text)
        self.assertNotIn('xác suất', text)
        self.assertIn('research_status=dev_pass_unconfirmed', text)

    def test_source_has_no_e02_dependency_or_ddl(self):
        src = (PKG / 'e10_pipeline.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        mods = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        names = [a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names]
        self.assertNotIn('repository', names)
        self.assertNotIn('model_service', names)
        self.assertNotIn('config', mods)
        self.assertNotRegex(src, r'(?i)\b(DROP|ALTER|TRUNCATE|DELETE|UPDATE)\s')


def load_daily(enabled, stage, e02_fail=(), fake_conn_log=None):
    """Nạp daily_pipeline.py thật với E02 bị thay bằng stub; không file log, không DB, không train."""
    events = fake_conn_log if fake_conn_log is not None else []
    stubs = {
        'stocktrain_e02.model_service': types.SimpleNamespace(
            run_symbol=lambda conn, sym, models: (_ for _ in ()).throw(RuntimeError('E02 loi'))
            if sym in e02_fail else [{'as_of': '2026-10-21'}],
            manifest_info=lambda: ({'experiment_id': 'E02_STUB'}, 'a' * 64)),
        'stocktrain_e02.repository': types.SimpleNamespace(
            persist_batch=lambda conn, batch: (events.append(('e02_commit', None)) or {'inserted': 5})),
        'stocktrain_e02.safe_fetch': types.SimpleNamespace(main=lambda: events.append(('fetch', None))),
    }
    spec = importlib.util.spec_from_file_location('stocktrain_e02.daily_under_test', PKG / 'daily_pipeline.py')
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs), \
            patch('logging.FileHandler', lambda *a, **k: logging.NullHandler()), \
            patch('logging.basicConfig', lambda *a, **k: None):
        spec.loader.exec_module(mod)
        conn = MagicMock(name='e02_conn')
        conn.close.side_effect = lambda: events.append(('e02_conn_closed', None))
        mod.connection = lambda: conn
        mod.E10_ENABLED = enabled
        mod.log = logging.getLogger('stocktrain.daily.test')
        with patch.dict(sys.modules, stubs):
            with patch.object(pipe, 'run_e10_stage', stage):
                try:
                    mod.main()
                    return mod, events, None, conn
                except Exception as exc:
                    return mod, events, exc, conn


class DailyPipelineIntegrationTests(unittest.TestCase):
    def test_flag_off_never_calls_e10_and_behaves_as_before(self):
        stage = MagicMock()
        _, events, exc, _ = load_daily(False, stage)
        self.assertIsNone(exc)
        stage.assert_not_called()
        self.assertEqual(len([e for e in events if e[0] == 'e02_commit']), 5)

    def test_flag_off_with_e02_failure_still_raises_same_error(self):
        stage = MagicMock()
        _, _, exc, conn = load_daily(False, stage, e02_fail=('VCB',))
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn('VCB', str(exc))
        stage.assert_not_called()

    def test_flag_on_runs_after_e02_commit_and_connection_closed(self):
        events = []
        stage = MagicMock(side_effect=lambda *a, **k: events.append(('e10', None)))
        _, events, exc, _ = load_daily(True, stage, fake_conn_log=events)
        self.assertIsNone(exc)
        stage.assert_called_once()
        kinds = [e[0] for e in events]
        self.assertLess(max(i for i, k in enumerate(kinds) if k == 'e02_commit'), kinds.index('e10'))
        self.assertLess(kinds.index('e02_conn_closed'), kinds.index('e10'))
        self.assertEqual(stage.call_args[0][0], cfg.SYMBOLS)

    def test_e10_exception_does_not_change_e02_success(self):
        stage = MagicMock(side_effect=ImportError('numpy missing'))
        _, _, exc, _ = load_daily(True, stage)
        self.assertIsNone(exc)

    def test_e02_failure_still_raises_and_e10_still_runs(self):
        stage = MagicMock()
        _, _, exc, _ = load_daily(True, stage, e02_fail=('VCB',))
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn('Có mã lỗi', str(exc))
        stage.assert_called_once()

    def test_e02_failure_plus_e10_failure_keeps_e02_error(self):
        stage = MagicMock(side_effect=RuntimeError('E10 hong'))
        _, _, exc, _ = load_daily(True, stage, e02_fail=('HPG', 'SSI'))
        self.assertIn('HPG, SSI', str(exc))

    def test_source_order_e10_between_finally_and_raise_and_lazy_import(self):
        src = (PKG / 'daily_pipeline.py').read_text(encoding='utf-8')
        self.assertLess(src.index('conn.close()'), src.index('if E10_ENABLED:'))
        self.assertLess(src.index('if E10_ENABLED:'), src.index('if failed:'))
        tree = ast.parse(src)
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertFalse(any('e10' in (getattr(n, 'module', '') or '') for n in top))


if __name__ == '__main__':
    unittest.main()
