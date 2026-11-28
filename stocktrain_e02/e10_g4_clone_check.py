"""G4b clone-only E10 check: content checksums + two-phase idempotency.

No fetch, E02, migration or training. Requires a FRESH test clone with no
E10 rows for the five requested (symbol, as_of, experiment, version) keys.
    python -B -m stocktrain_e02.e10_g4_clone_check --artifact PATH
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .e10_db_smoke_g3 import UnsafeDatabaseError, _count, assert_test_database

# Both tables use ma_du_doan as their primary key (verified against schema.sql).
_E02_HASH_SQL = {
    'profit': """SELECT md5(COALESCE(string_agg(row_to_json(t)::text, '|' ORDER BY t.ma_du_doan), ''))
                 FROM public.du_doan AS t""",
    'profit_meta': """SELECT md5(COALESCE(string_agg(row_to_json(t)::text, '|' ORDER BY t.ma_du_doan), ''))
                      FROM public.stocktrain_prediction_meta AS t""",
}


def _e02_hash(conn, table):
    with conn.cursor() as cur:
        cur.execute(_E02_HASH_SQL[table])
        digest = cur.fetchone()[0]
    conn.rollback()
    return digest


def check(connection_factory, symbols, artifact_path=None, out=print, stage=None, *,
          intentional_conflict=False) -> int:
    """Return 0 only if writing is safe AND repeatability passes. Offline tests may inject conflict."""
    if stage is None:
        from .e10_pipeline import run_e10_stage as stage
    symbols = tuple(symbols)
    expected = len(symbols)

    def clone_connection():
        conn = connection_factory()
        try:
            assert_test_database(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def snapshot():
        conn = clone_connection()
        try:
            return {
                'e02_counts': (_count(conn, 'profit'), _count(conn, 'profit_meta')),
                'e02_hashes': (_e02_hash(conn, 'profit'), _e02_hash(conn, 'profit_meta')),
                'e10_count': _count(conn, 'vol'),
            }
        finally:
            conn.close()

    before = snapshot()
    out('SAFETY GATE: current_database() includes test; VERIFY CLONE ISOLATION SEPARATELY')
    out(f'E02 trước: counts={before["e02_counts"]}, md5={before["e02_hashes"]}; E10={before["e10_count"]}')

    phases = []
    for name in ('lần 1: inserted', 'lần 2: unchanged'):
        summary = stage(symbols, clone_connection, artifact_path=artifact_path)
        phases.append((name, summary, snapshot()))
        out(f'{name}: {summary["counts"]}; research_status={summary.get("research_status")}')

    safe_problems, repeat_problems = [], []
    previous = before
    for name, summary, current in phases:
        counts = summary['counts']
        if not summary.get('artifact_loaded'):
            safe_problems.append(f'{name}: artifact chưa nạp')
        if current['e02_counts'] != before['e02_counts'] or current['e02_hashes'] != before['e02_hashes']:
            safe_problems.append(f'{name}: E02 THAY ĐỔI counts hoặc checksum nội dung')
        if counts['failed']:
            safe_problems.append(f'{name}: failed={counts["failed"]}')
        if current['e10_count'] - previous['e10_count'] != counts['inserted']:
            safe_problems.append(f'{name}: chênh số dòng E10 với inserted')
        if counts['stale']:
            repeat_problems.append(f'{name}: stale={counts["stale"]}')
        if counts['conflict'] and not intentional_conflict:
            repeat_problems.append(f'{name}: conflict={counts["conflict"]}')
        previous = current

    first = phases[0][1]['counts']
    second = phases[1][1]['counts']
    if not intentional_conflict:
        if first['inserted'] != expected or first['unchanged']:
            repeat_problems.append(f'lần 1 cần inserted={expected}, unchanged=0')
        if second['unchanged'] != expected or second['inserted']:
            repeat_problems.append(f'lần 2 cần unchanged={expected}, inserted=0')
    else:
        if first['inserted'] != expected or second['conflict'] < 1 or second['inserted']:
            repeat_problems.append('kịch bản tiêm conflict: lần 1 phải inserted hết, lần 2 phải có conflict')
        if first['conflict'] or second['unchanged'] + second['conflict'] != expected:
            repeat_problems.append('kịch bản tiêm conflict: tổng kết sai')

    safe_ok = not safe_problems
    repeat_ok = not repeat_problems
    out('AN TOÀN GHI: ' + ('PASS' if safe_ok else 'FAIL'))
    out('TÁI LẬP: ' + ('PASS có chủ đích (tiêm conflict)' if repeat_ok and intentional_conflict
                       else 'PASS' if repeat_ok else 'FAIL'))
    if not safe_ok or not repeat_ok:
        out('G4b CLONE CHECK: FAIL - ' + '; '.join(safe_problems + repeat_problems))
        return 2
    out('G4b CLONE CHECK: ' + ('PASS có chủ đích (tiêm conflict)' if intentional_conflict else 'PASS') +
        '. Chỉ chứng minh trên clone, không phải production.')
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='G4b E10 clone-only (2 phases); test DB only')
    parser.add_argument('--artifact', type=Path, default=None)
    opts = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        from .config import SYMBOLS, connection
        return check(connection, SYMBOLS, opts.artifact)
    except UnsafeDatabaseError:
        print('G4b CLONE CHECK STOP: UnsafeDatabaseError. Không có thay đổi DB.', file=sys.stderr)
        return 2
    except Exception as exc:
        from .audit_e10_prices_g2a import safe_database_error
        print(f'G4b CLONE CHECK STOP: {type(exc).__name__}{safe_database_error(exc)}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
