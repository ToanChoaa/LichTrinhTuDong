"""G4b OFFLINE tests: no PostgreSQL, no fetch, fake clock/connections."""
from __future__ import annotations
import logging
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from stocktrain_e02 import e10_input_policy as policy
from stocktrain_e02 import e10_pipeline as pipeline
from stocktrain_e02 import e10_preview as preview
from stocktrain_e02 import e10_repository as repo
from stocktrain_e02 import e10_g4_clone_check as clone
from stocktrain_e02.tests.test_e10_pipeline import Factory, make_repo, make_svc, run, load_daily

TZ = timezone(timedelta(hours=7))
BASE = date(2026, 1, 1)
DT = [BASE + timedelta(days=i) for i in range(200)]
CLOSE = [100.0 + i for i in range(200)]


class PriceSourceTests(unittest.TestCase):
    def test_last_61_only_not_old_139(self):
        self.assertEqual(policy.source_names(['A'] * 139 + ['KBS'] * 61), ['KBS'])
        self.assertEqual(policy.source_names(['A'] * 139 + ['KBS'] * 60 + ['A']), ['A', 'KBS'])

    def test_empty_none_mixed_null(self):
        self.assertEqual(policy.source_names([None] * 61), [None])
        self.assertEqual(policy.source_names([''] * 61), [None])
        self.assertEqual(policy.source_names(['KBS'] * 60 + [None]), ['KBS', None])
        self.assertEqual(policy.source_names([]), [])

    def test_stage_exact_61_sources(self):
        svc = make_svc()
        r = make_repo(rows=200)
        # Stub returns 200 chronological dates: old A outside 61, KBS in last 61.
        def fake_fetch(conn, symbol, as_of, limit=200):
            return DT, CLOSE, ['A'] * 139 + ['KBS'] * 61
        r.fetch_closes = fake_fetch
        with patch.object(pipeline, 'svc', svc), patch.object(pipeline, 'repo', r):
            summary = pipeline.run_e10_stage(('FPT',), Factory(), today=date(2026, 10, 24),
                                              now=datetime(2026, 10, 24, 16, 0, tzinfo=TZ))
        self.assertEqual(summary['counts']['inserted'], 1)
        self.assertEqual(r.saved[0][2]['price_sources'], ['KBS'])
        self.assertFalse(any(w['code'] == 'MIXED_PRICE_SOURCES' for w in r.saved[0][2]['warnings']))

        r.saved.clear()
        def mixed(conn, symbol, as_of, limit=200):
            return DT, CLOSE, ['A'] * 139 + ['KBS'] * 60 + ['A']
        r.fetch_closes = mixed
        with patch.object(pipeline, 'svc', svc), patch.object(pipeline, 'repo', r):
            pipeline.run_e10_stage(('FPT',), Factory(), today=date(2026, 10, 24),
                                    now=datetime(2026, 10, 24, 16, 0, tzinfo=TZ))
        self.assertEqual(r.saved[0][2]['price_sources'], ['A', 'KBS'])
        self.assertTrue(any(w['code'] == 'MIXED_PRICE_SOURCES' for w in r.saved[0][2]['warnings']))

    def test_stage_null_never_becomes_string(self):
        r = make_repo(rows=200)
        r.fetch_closes = lambda conn, symbol, as_of, limit=200: (DT, CLOSE, [None]*200)
        with patch.object(pipeline, 'svc', make_svc()), patch.object(pipeline, 'repo', r):
            pipeline.run_e10_stage(('FPT',), Factory(), today=date(2026, 10, 24))
        self.assertEqual(r.saved[0][2]['price_sources'], [None])

    def test_preview_uses_same_61_sources(self):
        rows = list(zip(DT, CLOSE, ['A']*139+['KBS']*61))
        observed = {}
        def predict(symbol, dates, prices, artifact, today=None):
            observed['length'] = len(dates)
            return {'warnings': [], 'symbol':symbol, 'as_of':dates[-1].isoformat()}
        with patch.object(preview, 'fetch_price_rows', return_value=rows), patch.object(preview, 'predict', predict):
            p = preview.preview_one('FPT', {}, as_of=date(2026, 10, 24), today=date(2026, 10, 24),
                                    connection_factory=lambda: None,
                                    now=datetime(2026, 10, 24, 16, 0, tzinfo=TZ))
        self.assertEqual(p['price_sources'], ['KBS'])
        self.assertEqual(observed['length'], 200)
        self.assertFalse(p['warnings'])

        rows = list(zip(DT, CLOSE, ['KBS']*199+[None]))
        with patch.object(preview, 'fetch_price_rows', return_value=rows), patch.object(preview, 'predict', predict):
            p = preview.preview_one('FPT', {}, as_of=date(2026, 10, 24), today=date(2026, 10, 24),
                                    connection_factory=lambda: None)
        self.assertEqual(p['price_sources'], ['KBS', None])
        self.assertEqual(p['warnings'][0]['code'], 'MIXED_PRICE_SOURCES')


class CloseGateTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 10, 24)
        self.dates = [date(2026, 8, 1) + timedelta(days=i) for i in range(85)]
        self.assertEqual(self.dates[-1], self.today)
        self.prices = list(range(100, 185))
        self.sources = ['KBS']*85

    def test_before_after_threshold_and_previous_day(self):
        d, c, s, excluded = policy.final_close_prices(self.dates, self.prices, self.sources,
            now=datetime(2026, 10, 24, 15, 29, tzinfo=TZ))
        self.assertEqual((len(d), len(c), len(s), excluded), (84, 84, 84, self.today))
        d, c, s, excluded = policy.final_close_prices(self.dates, self.prices, self.sources,
            now=datetime(2026, 10, 24, 15, 30, tzinfo=TZ))
        self.assertEqual((len(d), excluded), (85, None))
        d, c, s, excluded = policy.final_close_prices(self.dates[:-1], self.prices[:-1], self.sources[:-1],
            now=datetime(2026, 10, 24, 15, 29, tzinfo=TZ))
        self.assertEqual((len(d), excluded), (84, None))

    def test_utc_input_and_invalid_cutoff(self):
        d, *_ = policy.final_close_prices(self.dates, self.prices, self.sources,
             now=datetime(2026, 10, 24, 8, 29, tzinfo=timezone.utc))
        self.assertEqual(len(d), 84)
        with self.assertRaises(ValueError):
            policy.final_close_prices(self.dates, self.prices, self.sources,
                now=datetime(2026, 10, 24, 15, 0, tzinfo=TZ), cutoff='25:99')

    def test_stage_excludes_latest_and_no_write_under_61(self):
        r = make_repo(rows=61)
        ds = self.dates[-61:]
        r.fetch_closes = lambda *args, **kwargs: (ds, self.prices[-61:], self.sources[-61:])
        with patch.object(pipeline, 'repo', r), patch.object(pipeline, 'svc', make_svc()):
            with self.assertLogs('stocktrain.daily.e10','WARNING') as logs:
                out = pipeline.run_e10_stage(('FPT',), Factory(), today=self.today,
                       now=datetime(2026, 10, 24, 15, 0, tzinfo=TZ))
        self.assertEqual(out['counts']['failed'], 1)
        self.assertFalse(r.saved)
        self.assertIn('FINAL CLOSE HOLD', '\n'.join(logs.output))

    def test_stage_stale_previous_date_skip_no_write(self):
        r = make_repo(rows=85)
        r.fetch_closes = lambda *args, **kwargs: (self.dates, self.prices, self.sources)
        svc = make_svc(stale_for=('FPT',))
        with patch.object(pipeline, 'repo', r), patch.object(pipeline, 'svc', svc):
            out = pipeline.run_e10_stage(('FPT',), Factory(), today=self.today,
                  now=datetime(2026, 10, 24, 15, 0, tzinfo=TZ))
        self.assertEqual(out['counts']['stale'], 1)
        self.assertFalse(r.saved)

    def test_preview_uses_gate_when_today(self):
        rows = list(zip(self.dates, self.prices, self.sources))
        observed = {}
        def spy(symbol, dates, prices, artifact, today=None):
            observed['last'] = dates[-1]
            return {'warnings': []}
        with patch.object(preview, 'fetch_price_rows', return_value=rows), patch.object(preview, 'predict', spy):
            with self.assertLogs('stocktrain.e10.preview','WARNING'):
                preview.preview_one('FPT', {}, as_of=self.today, today=self.today,
                                    connection_factory=lambda: None,
                                    now=datetime(2026, 10, 24, 15, 0, tzinfo=TZ))
        self.assertEqual(observed['last'], self.today-timedelta(days=1))


class RepositoryNullTests(unittest.TestCase):
    def test_sql_null_from_empty_none_and_mixed(self):
        # Parse via private validator; no SQL transaction or DB connection needed.
        from stocktrain_e02 import e10_service as svc
        base = {'symbol':'FPT','is_stale':False,'model_name':'HAR_OLS','horizon':5,
            'research_status':svc.RESEARCH_STATUS, 'artifact_version':svc.ARTIFACT_VERSION,
            'experiment_id':svc.EXPERIMENT_ID,'volatility_unit':svc.VOLATILITY_UNIT,
            'source_close_sha256':'0'*64,'artifact_sha256':svc.PINNED_ARTIFACT_SHA256,
            'rv5':-3.0,'rv20':-3.0,'rv60':-3.0,'predicted_log_volatility':-3.0,
            'predicted_volatility':0.05,'as_of':'2026-10-23','trained_until':'2026-09-01',
            'warnings':[]}
        for src in ([], [None], [''], ['   '], ['KBS',None], None):
            with self.subTest(src=src):
                self.assertIsNone(repo._checked_result({**base, 'price_sources':src})['nguon_gia'])
        self.assertEqual(repo._checked_result({**base,'price_sources':['KBS']})['nguon_gia'], 'KBS')


class RedactionTests(unittest.TestCase):
    def test_e10_outer_no_raw_exception_or_traceback(self):
        secret = 'password=HUNTER2_secret_123'
        def fail(*args, **kwargs):
            raise RuntimeError(secret)
        events = []
        with self.assertLogs('stocktrain.daily.test','ERROR') as logs:
            load_daily(True, fail, fake_conn_log=events)
        self.assertNotIn(secret, '\n'.join(logs.output))
        self.assertNotIn('Traceback', '\n'.join(logs.output))

    def test_sensitive_pg_diag_is_never_logged(self):
        secret = 'TOPSECRET_DO_NOT_LOG'
        class PgBoom(Exception):
            pgcode = '08006'
            diag = type('Diag', (), {'message_primary': secret})()
        with self.assertLogs('stocktrain.daily.e10','ERROR') as logs:
            run(make_svc(artifact_error=PgBoom('password=' + secret)),
                make_repo(), Factory(), symbols=('FPT',))
        msg = '\n'.join(logs.output)
        self.assertNotIn(secret, msg)
        self.assertIn('08006', msg)

    def test_stage_no_raw_exception_even_on_artifact(self):
        secret = 'password=HUNTER2_secret_123'
        with self.assertLogs('stocktrain.daily.e10','ERROR') as logs:
            out = run(make_svc(artifact_error=ValueError(secret)), make_repo(), Factory(), symbols=('FPT',))
        self.assertEqual(out['counts']['failed'], 1)
        self.assertNotIn(secret, '\n'.join(logs.output))
        self.assertNotIn('Traceback', '\n'.join(logs.output))

    def test_artifact_missing_summary_logged(self):
        with self.assertLogs('stocktrain.daily.e10', 'INFO') as logs:
            run(make_svc(artifact_error=ValueError('secret')), make_repo(), Factory(), symbols=('FPT',))
        self.assertIn('E10 SUMMARY:', '\n'.join(logs.output))
        self.assertIn('failed=1', '\n'.join(logs.output))


class CloneTests(unittest.TestCase):
    class Conn:
        def close(self): pass

    def run_check(self, outcomes, hashes=None, intentional=False):
        state = {'runs':0, 'e10':0}
        output=[]
        symbols=('FPT','HPG','VCB','VNM','SSI')
        def stage(syms, connection_factory, artifact_path=None):
            counts=outcomes[state['runs']]
            state['runs']+=1
            state['e10']+=counts['inserted']
            return {'artifact_loaded':True,'counts':counts,'research_status':'dev_pass_unconfirmed'}
        def count(conn, relation):
            return 125 if relation!='vol' else state['e10']
        def checksum(conn, tbl):
            return (hashes or {}).get((state['runs'],tbl),'same-digest')
        with patch.object(clone,'assert_test_database'),patch.object(clone,'_count',side_effect=count),\
             patch.object(clone,'_e02_hash',side_effect=checksum):
            ret=clone.check(self.Conn, symbols, out=output.append, stage=stage,
                            intentional_conflict=intentional)
        return ret, '\n'.join(output)

    def make(self,**kwargs):
        return {'inserted':0,'unchanged':0,'conflict':0,'stale':0,'failed':0,**kwargs}

    def test_inserted_then_unchanged_pass(self):
        ret,logs=self.run_check([self.make(inserted=5),self.make(unchanged=5)])
        self.assertEqual(ret,0)
        self.assertIn('AN TOÀN GHI: PASS',logs)
        self.assertIn('TÁI LẬP: PASS',logs)

    def test_conflict_second_fails_normally(self):
        ret,logs=self.run_check([self.make(inserted=5),self.make(unchanged=4,conflict=1)])
        self.assertEqual(ret,2)
        self.assertIn('conflict=1', logs)

    def test_explicit_injected_conflict_pass(self):
        ret,logs=self.run_check([self.make(inserted=5),self.make(unchanged=4,conflict=1)],intentional=True)
        self.assertEqual(ret,0)
        self.assertIn('PASS có chủ đích',logs)

    def test_content_changed_but_same_count_fails(self):
        h={(2,'profit'):'tampered'}
        ret,logs=self.run_check([self.make(inserted=5),self.make(unchanged=5)], hashes=h)
        self.assertEqual(ret,2)
        self.assertIn('checksum nội dung', logs)

    def test_fail_stale_count_mismatch(self):
        ret,logs=self.run_check([self.make(inserted=5, failed=1),self.make(unchanged=5)])
        self.assertEqual(ret,2)
        self.assertIn('AN TOÀN GHI: FAIL', logs)
        ret,logs=self.run_check([self.make(inserted=5),self.make(unchanged=4,stale=1)])
        self.assertEqual(ret,2)
        self.assertIn('TÁI LẬP: FAIL',logs)

    def test_query_checksum_ordered_by_pk(self):
        self.assertIn('ORDER BY t.ma_du_doan', clone._E02_HASH_SQL['profit'])
        self.assertIn('ORDER BY t.ma_du_doan', clone._E02_HASH_SQL['profit_meta'])
        self.assertIn('row_to_json(t)::text', clone._E02_HASH_SQL['profit'])


if __name__ == '__main__':
    unittest.main()
