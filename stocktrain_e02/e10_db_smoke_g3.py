"""G3 E10 smoke test: NEVER use production. Hard gate DB name contains 'test'.

Prerequisites: clone of PostgreSQL schema/data; E10 migration already applied;
G2 module+preview deployed; E10 artifact with verified sidecar available.
This test actually WRITES E10 rows on the TEST CLONE only.
"""
from __future__ import annotations

import argparse
import copy
import sys
from datetime import date, datetime, timedelta, timezone

from .e10_preview import preview_one
from .e10_repository import get_history, get_latest, save_prediction
from .e10_service import SYMBOLS, artifact_path_from_environment, load_artifact


class UnsafeDatabaseError(RuntimeError):
    """The database does not have the required 'test' name marker."""


def assert_test_database(conn):
    """Only SELECT current_database(), then ROLLBACK, before ANY work."""
    if getattr(conn, 'autocommit', False):
        raise UnsafeDatabaseError('Refused: connection has autocommit enabled')
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT current_database()')
            row = cur.fetchone()
        name = str(row[0]) if row else ''
        if 'test' not in name.lower():
            raise UnsafeDatabaseError('Refused: database name does not contain test')
    finally:
        conn.rollback()


def _count(conn, relation):
    # Trusted compile-time whitelist: never interpolate caller/user input.
    queries = {
        'profit': 'SELECT count(*) FROM public.du_doan',
        'profit_meta': 'SELECT count(*) FROM public.stocktrain_prediction_meta',
        'vol': 'SELECT count(*) FROM public.du_doan_bien_dong',
    }
    if relation not in queries:
        raise ValueError('Unknown relation label')
    with conn.cursor() as cur:
        cur.execute(queries[relation])
        result = int(cur.fetchone()[0])
    conn.rollback()
    return result


class _FailAfterInsertCursor:
    """Execute the real INSERT on clone then force rollback before fetch/commit."""
    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self._cursor.__exit__(*args)

    def execute(self, sql, params=None):
        self._cursor.execute(sql, params)
        if sql.lstrip().startswith('INSERT INTO public.du_doan_bien_dong'):
            raise RuntimeError('SMOKE_INJECT_AFTER_E10_INSERT')

    def fetchone(self):
        return self._cursor.fetchone()


class _FailAfterInsertConnection:
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _FailAfterInsertCursor(self._conn.cursor())

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()


def smoke(connection_factory, artifact, today=None, out=print):
    """Hard-gate EVERY new connection to a DB with 'test' in the name."""
    today = today or datetime.now(timezone(timedelta(hours=7))).date()

    def clone_connection():
        conn = connection_factory()
        try:
            assert_test_database(conn)
        except Exception:
            conn.close()
            raise
        return conn

    check = clone_connection()
    try:
        before_e02 = (_count(check, 'profit'), _count(check, 'profit_meta'))
        before_e10 = _count(check, 'vol')
    finally:
        check.close()
    out('SAFETY PASS: current_database() includes test; clone only')
    out(f'E02 baseline counts: predictions={before_e02[0]}, metadata={before_e02[1]}')

    results = []
    for symbol in SYMBOLS:
        row = preview_one(symbol, artifact, as_of=today, today=today,
                          connection_factory=clone_connection)
        if row['is_stale']:
            raise RuntimeError('SMOKE STOP: stale Clone price for ' + symbol)
        results.append(row)
        out(f'(a) preview {symbol}: PASS, as_of={row["as_of"]}, NOT SAVED')

    # Require pristine E10 unique keys, so 5 inserted is actually proven.
    for p in results:
        conn = clone_connection()
        try:
            existing = get_history(conn, p['symbol'], limit=200)
            if any(x['as_of'] == p['as_of'] and x['experiment_id'] == p['experiment_id']
                   and x['artifact_version'] == p['artifact_version'] for x in existing):
                raise RuntimeError('SMOKE STOP: E10 key exists; restore a fresh test clone')
        finally:
            conn.close()

    for phase in ('inserted', 'unchanged'):
        count = 0
        for p in results:
            conn = clone_connection()
            try:
                value = save_prediction(conn, p)
            finally:
                conn.close()
            if value['status'] != phase:
                raise RuntimeError(f'SMOKE {phase} did not match actual: {p["symbol"]} -> {value["status"]}')
            count += 1
        out(f'({"b" if phase == "inserted" else "c"}) {phase}: {count}/5 PASS')

    check = clone_connection()
    try:
        after_e10 = _count(check, 'vol')
    finally:
        check.close()
    if after_e10 != before_e10 + 5:
        raise RuntimeError('SMOKE ERROR: E10 row count differs from +5')

    p_bad = copy.deepcopy(results[0])
    p_bad['source_close_sha256'] = 'a' * 64 if p_bad['source_close_sha256'] != 'a' * 64 else 'b' * 64
    conn = clone_connection()
    try:
        conflicted = save_prediction(conn, p_bad)
    finally:
        conn.close()
    if conflicted['status'] != 'conflict':
        raise RuntimeError('SMOKE ERROR: source SHA conflict not detected')
    out('(d) changed source_sha256: conflict PASS; original row kept')

    # Synthetic, distinct key ON A TEST CLONE only; inject failure immediately
    # after its INSERT and assert rollback removed it. No commit ever occurs.
    p_fail = copy.deepcopy(results[0])
    p_fail['as_of'] = '2040-01-02'
    conn = clone_connection()
    try:
        try:
            save_prediction(_FailAfterInsertConnection(conn), p_fail)
        except RuntimeError as exc:
            if str(exc) != 'SMOKE_INJECT_AFTER_E10_INSERT':
                raise
        else:
            raise RuntimeError('SMOKE ERROR: injected failure did not raise')
    finally:
        conn.close()
    conn = clone_connection()
    try:
        after_failure = _count(conn, 'vol')
    finally:
        conn.close()
    if after_failure != after_e10:
        raise RuntimeError('SMOKE ERROR: injected row survived rollback')
    out('(e) forced exception immediately after E10 INSERT: ROLLBACK PASS')

    for p in results:
        conn = clone_connection()
        try:
            latest = get_latest(conn, p['symbol'])
            history = get_history(conn, p['symbol'], limit=10)
        finally:
            conn.close()
        if latest is None or not history or latest['as_of'] != p['as_of']:
            raise RuntimeError('SMOKE ERROR: latest/history mismatch ' + p['symbol'])
        out(f'(f) latest/history {p["symbol"]}: PASS rows={len(history)}')

    conn = clone_connection()
    try:
        after_e02 = (_count(conn, 'profit'), _count(conn, 'profit_meta'))
        final_e10 = _count(conn, 'vol')
    finally:
        conn.close()
    if after_e02 != before_e02 or final_e10 != before_e10 + 5:
        raise RuntimeError('SMOKE ERROR: E02 rows changed or E10 count is unexpected')
    out(f'(g) E02 counts unchanged: {before_e02} -> {after_e02}; PASS')
    out('G3 TEST-CLONE SMOKE: PASS. Never run against production.')


def main(argv=None):
    parser = argparse.ArgumentParser(description='G3 smoke test WRITES ONLY to database named *test*')
    parser.add_argument('--artifact', default=str(artifact_path_from_environment()))
    opts = parser.parse_args(argv)
    try:
        artifact = load_artifact(opts.artifact)
        from .config import connection
        smoke(connection, artifact)
        return 0
    except UnsafeDatabaseError as exc:
        print(f'G3 SMOKE STOP: {type(exc).__name__}: {exc}. Production never written.', file=sys.stderr)
        return 2
    except RuntimeError as exc:
        # Fixed smoke-test messages only (no DSN/credentials); keep the real reason visible.
        print(f'G3 SMOKE STOP: {exc}. No further DB writes.', file=sys.stderr)
        return 2
    except Exception as exc:
        from .audit_e10_prices_g2a import safe_database_error
        print(f'G3 SMOKE STOP: {type(exc).__name__}{safe_database_error(exc)}. No further DB writes.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())