r"""G5 offline contract tests: Flask test client + fake repositories, NEVER DB.

Run from the project root:
    .\.venv-1\Scripts\python.exe -m unittest discover -s stocktrain_e02/tests -p test_e10_api.py -v

The local synthetic package isolates api.py and e10_api.py from E02 model,
artifacts, NumPy, psycopg2 and PostgreSQL. Actual source files are imported.
"""
from __future__ import annotations

import ast
import importlib.util
import re
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask


PROJECT = Path(__file__).resolve().parents[1]
PKG = '_g5_contract_test_package'
E02_ROUTES = (
    '/api/health', '/api/stocks', '/api/prices', '/api/models',
    '/api/predictions/latest', '/api/predictions/history',
)
E10_ROUTES = ('/api/volatility/latest', '/api/volatility/history')
RR_ROUTES = ('/api/risk-return/latest',)  # G7a
EXPECTED_KEYS = {
    'symbol', 'as_of', 'horizon', 'model_name', 'experiment_id',
    'predicted_volatility', 'predicted_log_volatility', 'volatility_unit',
    'trained_until', 'created_at', 'research_status', 'artifact_version',
    'artifact_sha256', 'source_sha256', 'rv5', 'rv20', 'rv60', 'warnings',
    'price_source', 'record_status', 'age_weekdays', 'is_stale', 'stale_basis',
}


def _record(as_of='2026-10-23'):
    return {
        'symbol': 'FPT', 'as_of': as_of, 'horizon': 5, 'model_name': 'HAR_OLS',
        'experiment_id': 'E10_H5_VOL_HAR_S0_SEED42',
        'predicted_volatility': 0.0125, 'predicted_log_volatility': -4.38,
        'volatility_unit': 'daily_log_return_rms (fraction, chưa annualize)',
        'trained_until': '2026-08-31', 'created_at': '2026-10-23T16:01:00',
        'research_status': 'dev_pass_unconfirmed',
        'artifact_version': 'e10_har_artifact_v0',
        'artifact_sha256': 'a' * 64, 'source_sha256': 'b' * 64,
        'rv5': -4.1, 'rv20': -4.2, 'rv60': -4.3,
        'warnings': [{'code': 'SAVED_WARNING', 'note': 'giữ nguyên dữ liệu'}],
        'status': 'OK', 'price_source': None,
    }


class _Conn:
    def __init__(self, rows=None):
        self.closed = False
        self.rows = rows or []
        self.executed = []

    def close(self):
        self.closed = True

    def cursor(self):
        conn = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, statement, parameters=None):
                conn.executed.append((statement, parameters))

            def fetchall(self):
                statement = conn.executed[-1][0]
                if 'FROM co_phieu' in statement:
                    return [('FPT', 'FPT Corporation')]
                if 'FROM gia_co_phieu' in statement:
                    return [('2026-10-23', 100, 110, 90, 105, 1000)]
                if 'FROM du_doan d' in statement:
                    return [(
                        'FPT', 'LSTM', '2026-10-23', '2026-10-30', 0.05,
                        'UP', 'LOW', '2026-09-30', [], '', True,
                        'E02', 'hash_e02',
                    )]
                return list(conn.rows)

        return Cursor()


def _module(name: str, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, PROJECT / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class G5E10ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = {name: value for name, value in sys.modules.items()
                        if name == PKG or name.startswith(PKG + '.')}
        pkg = _module(PKG)
        pkg.__path__ = [str(PROJECT)]
        cls.config = _module(
            PKG + '.config', BUNDLE_ROOT=PROJECT, E10_FINAL_CLOSE_AFTER='15:30',
            SYMBOLS=('FPT', 'HPG', 'VCB', 'VNM', 'SSI'),
            MODEL_NAMES=('LinearRegression', 'RandomForest', 'XGBoost', 'SVM (SVR)', 'LSTM'),
            connection=Mock(side_effect=AssertionError('real DB access is forbidden')),
        )
        cls.repo = _module(
            PKG + '.e10_repository',
            get_latest=Mock(side_effect=AssertionError('fake repository not configured')),
            get_history=Mock(side_effect=AssertionError('fake repository not configured')),
        )
        _module(PKG + '.repository', json_safe=lambda x: x)
        _module(PKG + '.model_service', manifest_info=lambda: ({
            'experiment_id': 'E02', 'horizon': 5, 'symbols': ['FPT'],
            'reliability_notice': 'E02 existing notice',
        }, 'digest_e02'))
        _module(PKG + '.audit_e10_prices_g2a',
                safe_database_error=lambda exc: ': pgcode=' + str(exc.pgcode))
        cls.policy = _load(PKG + '.e10_input_policy', 'e10_input_policy.py')
        cls.e10 = _load(PKG + '.e10_api', 'e10_api.py')
        cls.api = _load(PKG + '.api', 'api.py')

    @classmethod
    def tearDownClass(cls):
        for name in list(sys.modules):
            if name == PKG or name.startswith(PKG + '.'):
                del sys.modules[name]
        sys.modules.update(cls.previous)

    def setUp(self):
        self.conn = _Conn()
        self.patch_connection = patch.object(self.config, 'connection', return_value=self.conn)
        self.patch_latest = patch.object(self.repo, 'get_latest', return_value=_record())
        self.patch_history = patch.object(self.repo, 'get_history', return_value=[_record()])
        self.patch_clock = patch.object(self.e10, '_today_vn', return_value=date(2026, 10, 25))
        for p in (self.patch_connection, self.patch_latest, self.patch_history, self.patch_clock):
            p.start()
            self.addCleanup(p.stop)
        self.client = self.api.app.test_client()

    def test_route_inventory_from_actual_api_and_registration(self):
        source = ast.parse((PROJECT / 'api.py').read_text(encoding='utf-8'))
        bp_routes = []
        for node in source.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                            and isinstance(deco.func.value, ast.Name)
                            and deco.func.value.id == 'stocktrain_bp'
                            and deco.func.attr == 'get' and deco.args):
                        bp_routes.append('/api' + ast.literal_eval(deco.args[0]))
        self.assertCountEqual(bp_routes, E02_ROUTES)
        actual = {r.rule for r in self.api.app.url_map.iter_rules() if r.rule.startswith('/api/')}
        self.assertEqual(actual, set(E02_ROUTES) | set(E10_ROUTES) | set(RR_ROUTES))

    def test_bad_symbol_and_invalid_limits_never_open_connections(self):
        cases = [
            '/api/volatility/latest',
            '/api/volatility/latest?symbol=BAD',
            '/api/volatility/history',
            '/api/volatility/history?symbol=BAD',
        ] + ['/api/volatility/history?symbol=FPT&limit=' + value
             for value in ('0', '-1', 'abc', '201', '1.5', '')]
        for url in cases:
            with self.subTest(url=url):
                result = self.client.get(url)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(set(result.get_json()), {'error'})
        self.config.connection.assert_not_called()

    def test_case_insensitive_symbol_and_default_limit(self):
        result = self.client.get('/api/volatility/history?symbol=%20fpt%20')
        self.assertEqual(result.status_code, 200)
        self.repo.get_history.assert_called_once_with(self.conn, 'FPT', 30)
        self.assertTrue(self.conn.closed)

    def test_limit_maximum_200_and_201_rejected(self):
        result = self.client.get('/api/volatility/history?symbol=fpt&limit=200')
        self.assertEqual(result.status_code, 200)
        self.repo.get_history.assert_called_once_with(self.conn, 'FPT', 200)

    def test_exact_keys_and_saved_warning_null_source(self):
        result = self.client.get('/api/volatility/latest?symbol=fpt')
        self.assertEqual(result.status_code, 200)
        payload = result.get_json()
        self.assertEqual(set(payload), {'count', 'predictions', 'meta'})
        self.assertEqual(payload['count'], 1)
        self.assertEqual(payload['meta']['research_status'], 'dev_pass_unconfirmed')
        item = payload['predictions'][0]
        self.assertEqual(set(item), EXPECTED_KEYS)
        self.assertNotIn('status', item)
        self.assertNotIn('predicted_return', item)
        self.assertEqual(item['record_status'], 'OK')
        self.assertEqual(item['predicted_volatility'], 0.0125)
        self.assertIsNone(item['price_source'])
        self.assertEqual(item['warnings'], _record()['warnings'])
        self.assertTrue(self.conn.closed)

    def test_empty_latest_and_history_reasons(self):
        with patch.object(self.repo, 'get_latest', return_value=None):
            output = self.client.get('/api/volatility/latest?symbol=FPT')
            self.assertEqual(output.status_code, 200)
            self.assertEqual(output.get_json()['reason'], 'NO_E10_PREDICTION')
            self.assertEqual(output.get_json()['predictions'], [])
            self.assertEqual(output.get_json()['count'], 0)
        with patch.object(self.repo, 'get_history', return_value=[]):
            output = self.client.get('/api/volatility/history?symbol=FPT')
            self.assertEqual(output.status_code, 200)
            self.assertEqual(output.get_json()['reason'], 'NO_E10_PREDICTION')
            self.assertEqual(output.get_json()['predictions'], [])
            self.assertEqual(output.get_json()['count'], 0)

    def test_missing_table_pgcode_42p01_on_both_routes(self):
        class MissingTable(Exception):
            pgcode = '42P01'
        with patch.object(self.repo, 'get_latest', side_effect=MissingTable('db secret')):
            result = self.client.get('/api/volatility/latest?symbol=FPT')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()['reason'], 'E10_TABLE_NOT_FOUND')
            self.assertTrue(self.conn.closed)
        conn2 = _Conn()
        with patch.object(self.config, 'connection', return_value=conn2), \
             patch.object(self.repo, 'get_history', side_effect=MissingTable('db secret')):
            result = self.client.get('/api/volatility/history?symbol=FPT')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()['reason'], 'E10_TABLE_NOT_FOUND')
            self.assertTrue(conn2.closed)

    def test_db_failure_503_no_secret_in_json_or_logs(self):
        secret = 'DB_PASSWORD=TOP_SECRET_fake_4242'
        class DbFailure(Exception):
            pgcode = '08006'
        with patch.object(self.repo, 'get_latest', side_effect=DbFailure(secret)):
            with self.assertLogs(self.e10.__name__, level='ERROR') as logs:
                result = self.client.get('/api/volatility/latest?symbol=FPT')
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.get_json(), {'error': 'database_unavailable'})
            self.assertNotIn(secret, '\n'.join(logs.output) + str(result.get_json()))
            self.assertIn('DbFailure', '\n'.join(logs.output))
            self.assertTrue(self.conn.closed)

    def test_connection_failure_503_no_real_db(self):
        with patch.object(self.config, 'connection', side_effect=RuntimeError('password SECRET_VALUE')):
            with self.assertLogs(self.e10.__name__, level='ERROR') as logs:
                result = self.client.get('/api/volatility/latest?symbol=FPT')
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.get_json(), {'error': 'database_unavailable'})
            self.assertNotIn('SECRET_VALUE', str(result.get_json()) + ''.join(logs.output))

    def test_closed_on_bad_repository_record_and_exception(self):
        malformed = _record()
        del malformed['status']
        with patch.object(self.repo, 'get_latest', return_value=malformed):
            with self.assertLogs(self.e10.__name__, level='ERROR'):
                result = self.client.get('/api/volatility/latest?symbol=FPT')
            self.assertEqual(result.status_code, 503)
            self.assertTrue(self.conn.closed)

    def test_age_weekdays_weekend_threshold_today_and_future(self):
        cases = [
            ('2026-10-23', '2026-10-25', 0, False),  # Friday -> Sunday
            ('2026-10-24', '2026-10-25', 0, False),  # Saturday -> Sunday
            ('2026-10-25', '2026-10-25', 0, False),  # today
            ('2026-10-26', '2026-10-25', 0, False),  # future
            ('2026-10-23', '2026-10-26', 1, False),  # Friday -> Monday
            ('2026-10-16', '2026-10-23', 5, False),  # exact boundary
            ('2026-10-15', '2026-10-23', 6, True),   # stale one day later
            ('2026-10-17', '2026-10-25', 5, False),  # Saturday start
            ('2026-10-18', '2026-10-25', 5, False),  # Sunday start
        ]
        for observed, today_iso, age, stale in cases:
            with self.subTest(observed=observed, today=today_iso):
                self.assertEqual(
                    self.e10._age_weekdays(date.fromisoformat(observed), date.fromisoformat(today_iso)),
                    age)
                with patch.object(self.e10, '_today_vn', return_value=date.fromisoformat(today_iso)), \
                     patch.object(self.repo, 'get_latest', return_value=_record(observed)):
                    result = self.client.get('/api/volatility/latest?symbol=FPT')
                self.assertEqual(result.status_code, 200)
                item = result.get_json()['predictions'][0]
                self.assertEqual((item['age_weekdays'], item['is_stale']), (age, stale))
                self.assertEqual(item['stale_basis'], 'mon_fri_heuristic')

    def test_history_preserves_repository_descending_order(self):
        records = [_record('2026-10-23'), _record('2026-10-22'), _record('2026-10-21')]
        with patch.object(self.repo, 'get_history', return_value=records):
            result = self.client.get('/api/volatility/history?symbol=FPT&limit=3')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()['count'], 3)
        self.assertEqual([x['as_of'] for x in result.get_json()['predictions']],
                         ['2026-10-23', '2026-10-22', '2026-10-21'])
        self.assertEqual(result.get_json()['predictions'][0]['created_at'], records[0]['created_at'])

    def test_e02_json_and_routes_unchanged_on_e10_registration_failure(self):
        original_register = Flask.register_blueprint
        secret = 'password=must_not_log_123'

        def fail_e10_only(app, bp, *args, **kwargs):
            if bp.name == 'e10_volatility':
                raise RuntimeError(secret)
            return original_register(app, bp, *args, **kwargs)

        with patch.object(Flask, 'register_blueprint', fail_e10_only):
            with self.assertLogs(self.api.__name__, level='ERROR') as logs:
                e02_only = self.api.create_app()
        self.assertNotIn(secret, '\n'.join(logs.output))
        self.assertIn('RuntimeError', '\n'.join(logs.output))
        e02_routes = {r.rule for r in e02_only.url_map.iter_rules() if r.rule.startswith('/api/')}
        self.assertEqual(e02_routes, set(E02_ROUTES))
        self.assertEqual({r.rule for r in self.api.app.url_map.iter_rules()
                          if r.rule.startswith('/api/')}, set(E02_ROUTES) | set(E10_ROUTES) | set(RR_ROUTES))

        requests = (
            '/api/health', '/api/stocks', '/api/prices?symbol=FPT', '/api/models',
            '/api/predictions/latest?symbol=FPT',
            '/api/predictions/history?symbol=FPT',
        )
        # Existing E02 code executes for both app instances with identical fakes.
        with patch.object(self.api, 'connection', side_effect=lambda: _Conn()):
            old_client, new_client = e02_only.test_client(), self.api.app.test_client()
            for url in requests:
                with self.subTest(url=url):
                    old, new = old_client.get(url), new_client.get(url)
                    self.assertEqual(old.status_code, new.status_code)
                    self.assertEqual(old.get_json(), new.get_json())

    def test_blueprint_import_error_leaves_e02_available(self):
        with patch.dict(sys.modules, {PKG + '.e10_api': None}):
            with self.assertLogs(self.api.__name__, level='ERROR') as logs:
                e02_only = self.api.create_app()
        self.assertIn('ModuleNotFoundError', '\n'.join(logs.output))
        self.assertEqual({r.rule for r in e02_only.url_map.iter_rules()
                          if r.rule.startswith('/api/')}, set(E02_ROUTES))
        with patch.object(self.api, 'connection', side_effect=lambda: _Conn()):
            self.assertEqual(e02_only.test_client().get('/api/stocks').status_code, 200)

    def test_no_direct_inference_import_or_write_commands(self):
        source = (PROJECT / 'e10_api.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append((node.module or ''))
                imports.extend(alias.name for alias in node.names)
        for forbidden in ('e10_pipeline', 'e10_service', 'numpy'):
            self.assertFalse(any(x == forbidden or x.endswith('.' + forbidden) for x in imports),
                             (forbidden, imports))
        self.assertIsNone(re.search(r'\b(?:INSERT|UPDATE|DELETE|COMMIT)\b', source, re.I))
        self.assertNotIn('load_artifact(', source)
        self.assertNotIn('predict(', source)
        self.assertNotIn('predicted_return', source)


if __name__ == '__main__':
    unittest.main()
