r"""G7a offline contract tests: Flask test client + fake connections, NEVER DB.

Run from the project root:
    .\.venv-1\Scripts\python.exe -m unittest discover -s stocktrain_e02/tests -p test_risk_return_api.py -v
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
PKG = '_g7a_contract_test_package'
E02_ROUTES = (
    '/api/health', '/api/stocks', '/api/prices', '/api/models',
    '/api/predictions/latest', '/api/predictions/history',
)
E10_ROUTES = ('/api/volatility/latest', '/api/volatility/history')
RR_ROUTES = ('/api/risk-return/latest',)
BASELINE_SHA256 = {
    'e10_api.py': 'c140911e1b1647c51e9480c96a8ace4d6ae8ca145f4bca8912bef69beb4ba9ef',
    'e10_repository.py': '2bdcf255b68e2b75abdddea8dcd8c9a6db9bf37b5a2721e6e4ea4c5c64eaeb31',
}
E10_KEYS = {
    'symbol', 'as_of', 'horizon', 'model_name', 'experiment_id',
    'predicted_volatility', 'predicted_log_volatility', 'volatility_unit',
    'trained_until', 'created_at', 'research_status', 'artifact_version',
    'artifact_sha256', 'source_sha256', 'rv5', 'rv20', 'rv60', 'warnings',
    'price_source', 'record_status', 'age_weekdays', 'is_stale', 'stale_basis',
}
TOP_KEYS_OK = {'symbol', 'as_of', 'aligned', 'reason', 'used_latest_e10',
               'e02', 'e10', 'derived', 'context', 'meta'}
TOP_KEYS_FAIL = TOP_KEYS_OK - {'context'}

# --- mẫu thật FPT (mục 3.1, 3.2 của prompt bàn giao) ---
DESC = {'Volatility_20': 0.011717936371095845, 'historical_percentile': 6.837606837606838,
        'notice': 'Chỉ báo biến động mô tả, chưa phải mô hình dự báo rủi ro.'}
BUNDLE = 'e959e55ddce338768b7e6da52c5734aed6b6080579860242105675d0ece6b49c'
MODELS = [('LinearRegression', -0.025585, 'DOWN'), ('LSTM', 0.018698, 'UP'),
          ('RandomForest', -0.005637, 'DOWN'), ('SVM (SVR)', -0.020964, 'DOWN'),
          ('XGBoost', -0.021867, 'DOWN')]
GOLD_DERIVED = {
    'horizon_sessions': 5, 'return_median_pct': -2.0964, 'return_min_pct': -2.5585,
    'return_max_pct': 1.8698, 'model_agreement': {'same_sign_as_median': 4, 'total': 5},
    'sigma_daily_pct': 1.1303, 'sigma_5d_pct': 2.5273, 'sigma_annualized_pct': 17.9423,
    'z_score': -0.8295, 'band_1sigma_pct': [-4.6237, 0.4309],
    'band_2sigma_pct': [-7.1511, 2.9583],
    'assumptions': [
        'sigma_5d = sigma_daily*sqrt(5): giả định lợi suất các ngày độc lập',
        'sigma_annualized = sigma_daily*sqrt(252): chỉ để hiển thị quy đổi'],
}
GOLD_CONTEXT = {'volatility_20_pct': 1.1718, 'historical_percentile': 6.8376,
                'e10_over_vol20': 0.9646}


def e10_raw(as_of='2026-10-22'):
    """Bản ghi đúng định dạng e10_repository.get_history (có 'status', chưa có age)."""
    return {
        'symbol': 'FPT', 'as_of': as_of, 'horizon': 5, 'model_name': 'HAR_OLS',
        'experiment_id': 'E10_H5_VOL_HAR_S0_SEED42',
        'predicted_volatility': 0.011302598943, 'predicted_log_volatility': -4.473913972097,
        'volatility_unit': 'daily_log_return_rms (fraction, chưa annualize)',
        'trained_until': '2024-12-09', 'created_at': '2026-10-22T15:15:10.365844+07:00',
        'research_status': 'dev_pass_unconfirmed', 'artifact_version': 'e10_har_artifact_v0',
        'artifact_sha256': 'dacd7e4dc0bbb0d67100060492c0386f3c2e05fa7ab9ad1bdc1d78f4666918ac',
        'source_sha256': '51fec5c83149f741cf6bb8aef7d5d86d544bc5a5813b42efa2ac4d2c8f7f8a38',
        'rv5': -4.701434715931, 'rv20': -4.326373591888, 'rv60': -4.068939695999,
        'warnings': [{'code': 'CALENDAR_GAP', 'days': 6, 'from': '2026-08-28',
                      'note': 'Possible market holiday; exchange calendar not verified',
                      'to': '2026-09-03'}],
        'status': 'OK', 'price_source': 'KBS',
    }


def e02_rows(as_of='2026-10-22', returns=None):
    out = []
    for i, (model, ret, trend) in enumerate(MODELS):
        value = ret if returns is None else returns[i]
        out.append(('FPT', model, as_of, '2026-10-29', value, trend, 'LOW', '2025-08-19',
                    [], dict(DESC), True, 'E02_H5_F1_T0_S0_SEED42', BUNDLE))
    return out


class _Conn:
    """Kết nối giả cho cả E10 (chỉ close) và E02 (ghi lại mọi lời gọi)."""

    def __init__(self, by_dates=None, latest=None, fail_on_execute=None):
        self.by_dates, self.latest = by_dates or [], latest or []
        self.fail_on_execute = fail_on_execute
        self.executed, self.session, self.rolled_back, self.closed = [], None, 0, False

    def set_session(self, **kwargs):
        self.session = kwargs

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True

    def cursor(self):
        conn = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, statement, parameters=None):
                if conn.fail_on_execute is not None:
                    raise conn.fail_on_execute
                conn.executed.append((statement, parameters))

            def fetchall(self):
                statement = conn.executed[-1][0]
                return list(conn.by_dates if '::date[]' in statement else conn.latest)

        return Cursor()


def _module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, PROJECT / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class G7aRiskReturnTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = {n: v for n, v in sys.modules.items()
                        if n == PKG or n.startswith(PKG + '.')}
        pkg = _module(PKG)
        pkg.__path__ = [str(PROJECT)]
        cls.config = _module(
            PKG + '.config', BUNDLE_ROOT=PROJECT, E10_FINAL_CLOSE_AFTER='15:30',
            SYMBOLS=('FPT', 'HPG', 'VCB', 'VNM', 'SSI'),
            MODEL_NAMES=('LinearRegression', 'RandomForest', 'XGBoost', 'SVM (SVR)', 'LSTM'),
            connection=Mock(side_effect=AssertionError('real DB access is forbidden')))
        cls.repo = _module(
            PKG + '.e10_repository',
            get_latest=Mock(side_effect=AssertionError('not used by G7a')),
            get_history=Mock(side_effect=AssertionError('fake repository not configured')))
        _module(PKG + '.repository', json_safe=lambda x: x)
        _module(PKG + '.model_service', manifest_info=lambda: ({
            'experiment_id': 'E02', 'horizon': 5, 'symbols': ['FPT'],
            'reliability_notice': 'E02 existing notice'}, 'digest_e02'))
        _module(PKG + '.audit_e10_prices_g2a',
                safe_database_error=lambda exc: ': pgcode=' + str(exc.pgcode))
        _load(PKG + '.e10_input_policy', 'e10_input_policy.py')
        cls.e10 = _load(PKG + '.e10_api', 'e10_api.py')
        cls.rr = _load(PKG + '.risk_return_api', 'risk_return_api.py')
        cls.api = _load(PKG + '.api', 'api.py')

    @classmethod
    def tearDownClass(cls):
        for name in list(sys.modules):
            if name == PKG or name.startswith(PKG + '.'):
                del sys.modules[name]
        sys.modules.update(cls.previous)

    def setUp(self):
        self.e10_conn = _Conn()
        self.e02_conn = _Conn(by_dates=e02_rows())
        self.conns = [self.e10_conn, self.e02_conn]
        self.patches = [
            patch.object(self.config, 'connection', side_effect=lambda: self.conns.pop(0)),
            patch.object(self.repo, 'get_history', return_value=[e10_raw()]),
            patch.object(self.e10, '_today_vn', return_value=date(2026, 10, 23)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = self.api.app.test_client()

    def get(self, symbol='FPT'):
        return self.client.get('/api/risk-return/latest?symbol=' + symbol)

    def assertAllClosed(self):
        self.assertTrue(self.e10_conn.closed)
        self.assertTrue(self.e02_conn.closed)

    # ---------- thành công ----------
    def test_success_matches_golden_fixture(self):
        result = self.get('fpt')
        self.assertEqual(result.status_code, 200)
        body = result.get_json()
        self.assertEqual(set(body), TOP_KEYS_OK)
        self.assertEqual((body['symbol'], body['as_of'], body['aligned'], body['reason'],
                          body['used_latest_e10']), ('FPT', '2026-10-22', True, None, True))
        self.assertEqual(body['derived'], GOLD_DERIVED)
        self.assertEqual(body['context'], GOLD_CONTEXT)
        self.assertEqual(body['meta']['research_status'], 'dev_pass_unconfirmed')
        self.assertEqual(len(body['meta']['notes']), 4)
        self.assertEqual(body['e02']['count'], 5)
        self.assertEqual([p['model'] for p in body['e02']['predictions']],
                         [m[0] for m in MODELS])
        self.assertEqual(set(body['e10']), E10_KEYS)
        self.assertEqual((body['e10']['record_status'], body['e10']['age_weekdays'],
                          body['e10']['is_stale']), ('OK', 1, False))
        self.repo.get_history.assert_called_once_with(self.e10_conn, 'FPT', 10)
        self.assertAllClosed()

    def test_e02_block_is_verbatim_copy_of_e02_latest_route(self):
        body = self.get().get_json()
        route_conn = _Conn(latest=e02_rows())
        with patch.object(self.api, 'connection', return_value=route_conn):
            route = self.client.get('/api/predictions/latest?symbol=FPT').get_json()
        self.assertEqual(body['e02'], route)

    def test_e10_block_is_verbatim_output_of_e10_api_formatter(self):
        body = self.get().get_json()
        self.assertEqual(body['e10'], self.e10._to_output(e10_raw(), date(2026, 10, 23)))

    def test_e02_connection_is_read_only_parameterized_and_rolled_back(self):
        self.get()
        self.assertEqual(self.e02_conn.session,
                         {'readonly': True, 'isolation_level': 'REPEATABLE READ'})
        self.assertGreaterEqual(self.e02_conn.rolled_back, 1)
        self.assertEqual(len(self.e02_conn.executed), 1)  # có ngày chung → không cần truy vấn latest
        statement, params = self.e02_conn.executed[0]
        self.assertEqual(params, ('FPT', ['2026-10-22']))
        self.assertNotIn('FPT', statement)

    def test_older_common_date_sets_used_latest_false(self):
        history = [e10_raw('2026-10-22'), e10_raw('2026-10-21')]
        self.e02_conn.by_dates = e02_rows('2026-10-21')
        with patch.object(self.repo, 'get_history', return_value=history):
            body = self.get().get_json()
        self.assertEqual((body['as_of'], body['aligned'], body['used_latest_e10']),
                         ('2026-10-21', True, False))
        self.assertEqual(body['e10']['as_of'], '2026-10-21')
        self.assertEqual({p['as_of'] for p in body['e02']['predictions']}, {'2026-10-21'})
        self.assertEqual(self.e02_conn.executed[0][1], ('FPT', ['2026-10-22', '2026-10-21']))

    def test_duplicate_e10_as_of_uses_first_and_queries_date_once(self):
        history = [e10_raw('2026-10-22'), e10_raw('2026-10-22')]
        with patch.object(self.repo, 'get_history', return_value=history):
            self.get()
        self.assertEqual(self.e02_conn.executed[0][1], ('FPT', ['2026-10-22']))

    # ---------- nhánh không ghép được (200, aligned:false) ----------
    def _assert_fail_shape(self, body, reason):
        self.assertEqual(set(body), TOP_KEYS_FAIL)
        self.assertFalse(body['aligned'])
        self.assertEqual(body['reason'], reason)
        self.assertIsNone(body['derived'])
        self.assertEqual(body['meta']['research_status'], 'dev_pass_unconfirmed')

    def test_as_of_mismatch(self):
        self.e02_conn.by_dates = []
        self.e02_conn.latest = e02_rows('2026-10-20')
        result = self.get()
        self.assertEqual(result.status_code, 200)
        body = result.get_json()
        self._assert_fail_shape(body, 'AS_OF_MISMATCH')
        self.assertIsNone(body['as_of'])
        self.assertIsNone(body['used_latest_e10'])
        self.assertEqual(body['e02']['count'], 5)
        self.assertEqual(body['e10']['as_of'], '2026-10-22')
        self.assertEqual(len(self.e02_conn.executed), 2)  # by_dates rồi latest
        self.assertAllClosed()

    def test_e10_stale_has_null_derived(self):
        with patch.object(self.e10, '_today_vn', return_value=date(2026, 11, 10)):
            body = self.get().get_json()
        self._assert_fail_shape(body, 'E10_STALE')
        self.assertEqual(body['as_of'], '2026-10-22')
        self.assertTrue(body['e10']['is_stale'])
        self.assertEqual(body['e02']['count'], 5)

    def test_no_e10_prediction(self):
        self.e02_conn.by_dates = []
        self.e02_conn.latest = e02_rows()
        with patch.object(self.repo, 'get_history', return_value=[]):
            body = self.get().get_json()
        self._assert_fail_shape(body, 'NO_E10_PREDICTION')
        self.assertIsNone(body['e10'])
        self.assertEqual(body['e02']['count'], 5)
        self.assertEqual(len(self.e02_conn.executed), 1)  # không có ngày ứng viên → chỉ latest
        self.assertAllClosed()

    def test_e10_table_missing(self):
        class Missing(Exception):
            pgcode = '42P01'
        self.e02_conn.by_dates = []
        with patch.object(self.repo, 'get_history', side_effect=Missing('secret')):
            body = self.get().get_json()
        self._assert_fail_shape(body, 'E10_TABLE_NOT_FOUND')
        self.assertTrue(self.e10_conn.closed)

    def test_no_e02_prediction(self):
        self.e02_conn.by_dates = []
        self.e02_conn.latest = []
        body = self.get().get_json()
        self._assert_fail_shape(body, 'NO_E02_PREDICTION')
        self.assertEqual(body['e02'], {'count': 0, 'predictions': []})
        self.assertEqual(body['e10']['as_of'], '2026-10-22')

    # ---------- công thức ----------
    def test_compute_derived_golden(self):
        derived, context = self.rr.compute_derived(
            [m[1] for m in MODELS], 0.011302598943, 0.011717936371095845, 6.837606837606838)
        self.assertEqual(derived, GOLD_DERIVED)
        self.assertEqual(context, GOLD_CONTEXT)

    def test_median_zero_gives_null_agreement(self):
        derived, _ = self.rr.compute_derived([-0.01, 0.0, 0.0, 0.01], 0.01)
        self.assertEqual(derived['return_median_pct'], 0.0)
        self.assertIsNone(derived['model_agreement']['same_sign_as_median'])
        self.assertEqual(derived['model_agreement']['total'], 4)
        self.assertEqual(derived['z_score'], 0.0)

    def test_tiny_sigma_gives_null_z_but_keeps_bands(self):
        derived, _ = self.rr.compute_derived([0.01, 0.02, 0.03], 1e-7)
        self.assertIsNone(derived['z_score'])
        self.assertEqual(derived['return_median_pct'], 2.0)
        self.assertEqual(derived['band_1sigma_pct'], [2.0, 2.0])

    def test_context_null_when_missing_or_invalid(self):
        for vol20, pct in ((None, 5.0), (0.01, None), (0.0, 5.0), (-0.01, 5.0),
                           (float('nan'), 5.0), ('x', 5.0)):
            with self.subTest(vol20=vol20, pct=pct):
                self.assertIsNone(self.rr.compute_derived([0.01], 0.01, vol20, pct)[1])

    def test_missing_descriptive_risk_gives_null_context_still_aligned(self):
        rows = [r[:9] + (None,) + r[10:] for r in e02_rows()]
        self.e02_conn.by_dates = rows
        body = self.get().get_json()
        self.assertTrue(body['aligned'])
        self.assertIsNone(body['context'])
        self.assertEqual(body['derived'], GOLD_DERIVED)

    def test_uses_raw_return_not_rounded_percent(self):
        # predicted_return thô 0.0000004 → % làm tròn 4 chữ số sẽ là 0.0, thô×100 = 0.00004
        self.e02_conn.by_dates = e02_rows(returns=[4e-7] * 5)
        body = self.get().get_json()
        self.assertEqual(body['derived']['return_median_pct'], 0.0)
        # median thô khác 0 → 5/5 cùng dấu (nếu dùng số đã làm tròn sẽ ra None)
        self.assertEqual(body['derived']['model_agreement']['same_sign_as_median'], 5)
        self.assertEqual(body['e02']['predictions'][0]['predicted_return_percent'], 0.0)

    # ---------- lỗi ----------
    def test_bad_symbol_400_never_opens_connection(self):
        for url in ('/api/risk-return/latest', '/api/risk-return/latest?symbol=BAD',
                    '/api/risk-return/latest?symbol='):
            with self.subTest(url=url):
                result = self.client.get(url)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(set(result.get_json()), {'error'})
        self.config.connection.assert_not_called()
        self.repo.get_history.assert_not_called()

    def test_e10_connection_failure_503_no_leak(self):
        with patch.object(self.config, 'connection', side_effect=RuntimeError('password SECRET_VALUE')):
            with self.assertLogs(self.rr.__name__, level='ERROR') as logs:
                result = self.get()
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.get_json(), {'error': 'database_unavailable'})
        self.assertNotIn('SECRET_VALUE', str(result.get_json()) + ''.join(logs.output))

    def test_e02_query_failure_503_closes_both_connections_no_leak(self):
        class DbFailure(Exception):
            pgcode = '08006'
        self.e02_conn.fail_on_execute = DbFailure('DB_PASSWORD=TOP_SECRET_4242')
        with self.assertLogs(self.rr.__name__, level='ERROR') as logs:
            result = self.get()
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.get_json(), {'error': 'database_unavailable'})
        self.assertNotIn('TOP_SECRET_4242', str(result.get_json()) + ''.join(logs.output))
        self.assertIn('DbFailure', ''.join(logs.output))
        self.assertAllClosed()
        self.assertGreaterEqual(self.e02_conn.rolled_back, 1)

    def test_e10_repository_failure_503_closes_connection(self):
        class DbFailure(Exception):
            pgcode = '57P01'
        with patch.object(self.repo, 'get_history', side_effect=DbFailure('secret')):
            with self.assertLogs(self.rr.__name__, level='ERROR'):
                result = self.get()
        self.assertEqual(result.status_code, 503)
        self.assertTrue(self.e10_conn.closed)

    def test_malformed_e10_record_503(self):
        broken = e10_raw()
        del broken['status']
        with patch.object(self.repo, 'get_history', return_value=[broken]):
            with self.assertLogs(self.rr.__name__, level='ERROR'):
                result = self.get()
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.get_json(), {'error': 'database_unavailable'})

    # ---------- không đổi route cũ / hash / chỉ đọc ----------
    def test_route_inventory_e02_e10_unchanged_plus_exactly_one(self):
        actual = {r.rule for r in self.api.app.url_map.iter_rules() if r.rule.startswith('/api/')}
        self.assertEqual(actual, set(E02_ROUTES) | set(E10_ROUTES) | set(RR_ROUTES))

    def test_risk_return_skipped_when_e10_blueprint_unavailable(self):
        with patch.dict(sys.modules, {PKG + '.e10_api': None}):
            with self.assertLogs(self.api.__name__, level='ERROR'):
                only_e02 = self.api.create_app()
        self.assertEqual({r.rule for r in only_e02.url_map.iter_rules()
                          if r.rule.startswith('/api/')}, set(E02_ROUTES))

    def test_risk_return_import_failure_leaves_e02_and_e10(self):
        with patch.dict(sys.modules, {PKG + '.risk_return_api': None}):
            with self.assertLogs(self.api.__name__, level='ERROR') as logs:
                app = self.api.create_app()
        self.assertIn('Risk-return blueprint unavailable', '\n'.join(logs.output))
        self.assertEqual({r.rule for r in app.url_map.iter_rules() if r.rule.startswith('/api/')},
                         set(E02_ROUTES) | set(E10_ROUTES))

    def test_e10_files_hash_unchanged(self):
        for name, expected in BASELINE_SHA256.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((PROJECT / name).read_bytes()).hexdigest(), expected)

    def test_module_is_read_only_and_does_no_inference(self):
        source = (PROJECT / 'risk_return_api.py').read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'\b(?:INSERT|UPDATE|DELETE|COMMIT|DROP|ALTER|TRUNCATE)\b', source))
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or '')
                imported.update(a.name for a in node.names)
        for forbidden in ('numpy', 'e10_service', 'e10_pipeline', 'model_service'):
            self.assertFalse(any(x == forbidden or x.endswith('.' + forbidden) for x in imported))
        # SQL chỉ dùng tham số: không có f-string/format/% nối chuỗi vào câu lệnh
        self.assertNotIn('.format(', source)
        self.assertFalse(any(isinstance(n, ast.JoinedStr) for n in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
