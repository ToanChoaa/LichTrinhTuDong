"""G3 E10-only additive migration. DRY-RUN by default; never alters E02.

DRY-RUN executes the COMPLETE DDL inside a transaction then ROLLBACK;
verifies absence afterwards only if the E10 table was absent before.  An
existing table remains existing after rollback (by definition).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DDL = Path(__file__).resolve().with_name('migration_e10_additive.sql')
TABLE = 'public.du_doan_bien_dong'
EXPECTED_COLUMNS = {
    'ma_du_doan_bien_dong': ('bigint', None, False, 'nextval('),
    'ma_co_phieu': ('integer', None, False, None),
    'ngay_du_lieu': ('date', None, False, None),
    'ngay_tao': ('timestamp with time zone', None, False, 'now()'),
    'so_phien_du_bao': ('integer', None, False, None),
    'ten_mo_hinh': ('character varying', 30, False, None),
    'phien_ban_artifact': ('character varying', 60, False, None),
    'experiment_id': ('character varying', 100, False, None),
    'rv5': ('numeric', (20, 12), False, None),
    'rv20': ('numeric', (20, 12), False, None),
    'rv60': ('numeric', (20, 12), False, None),
    'gia_tri_log_du_doan': ('numeric', (20, 12), False, None),
    'bien_dong_du_doan': ('numeric', (20, 12), False, None),
    'don_vi': ('character varying', 100, False, None),
    'research_status': ('character varying', 50, False, None),
    'trang_thai': ('character varying', 30, False, None),
    'nguon_gia': ('character varying', 30, True, None),
    'source_sha256': ('character', 64, False, None),
    'artifact_sha256': ('character', 64, False, None),
    'ngay_huan_luyen_den': ('date', None, False, None),
    'canh_bao': ('jsonb', None, False, "'[]'::jsonb"),
}
EXPECTED_CONSTRAINTS = {
    'du_doan_bien_dong_pkey': ('p', ('PRIMARY KEY', 'ma_du_doan_bien_dong')),
    'du_doan_bien_dong_ma_co_phieu_fkey': ('f', ('FOREIGN KEY', 'ma_co_phieu', 'co_phieu', 'ON DELETE RESTRICT')),
    'du_doan_bien_dong_unique_key': ('u', ('UNIQUE', 'ma_co_phieu', 'ngay_du_lieu', 'so_phien_du_bao',
                                           'experiment_id', 'ten_mo_hinh', 'phien_ban_artifact')),
    'du_doan_bien_dong_horizon_check': ('c', ('CHECK', 'so_phien_du_bao', '= 5')),
    'du_doan_bien_dong_model_check': ('c', ('CHECK', 'ten_mo_hinh', 'HAR_OLS')),
    'du_doan_bien_dong_vol_check': ('c', ('CHECK', 'bien_dong_du_doan', '>=', '0')),
    'du_doan_bien_dong_status_check': ('c', ('CHECK', 'trang_thai', 'OK')),
    'du_doan_bien_dong_source_hash_check': ('c', ('CHECK', 'source_sha256', '0-9a-f', '64')),
    'du_doan_bien_dong_artifact_hash_check': ('c', ('CHECK', 'artifact_sha256', '0-9a-f', '64')),
    'du_doan_bien_dong_warning_check': ('c', ('CHECK', 'jsonb_typeof', 'canh_bao', 'array')),
}
INDEX_NAME = 'idx_e10_vol_symbol_asof_created'


class E10SchemaMismatch(ValueError):
    """The pre-existing E10 relation is not this approved additive schema."""


def _exists(cur) -> bool:
    cur.execute("SELECT to_regclass('public.du_doan_bien_dong')")
    return cur.fetchone()[0] is not None


def schema_differences(cur) -> list[str]:
    """Compare column definitions, named constraints and lookup-index signature.

    Checking a pre-existing relation BEFORE CREATE TABLE IF NOT EXISTS avoids
    silently adopting an incompatible schema.  Requires PostgreSQL catalogs.
    """
    differences = []
    cur.execute('''SELECT column_name, data_type, character_maximum_length,
                          numeric_precision, numeric_scale, is_nullable, column_default
                   FROM information_schema.columns
                   WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position''',
                ('public', 'du_doan_bien_dong'))
    actual = {r[0]: r[1:] for r in cur.fetchall()}
    if set(actual) != set(EXPECTED_COLUMNS):
        differences.append('Columns: missing=' + ','.join(sorted(set(EXPECTED_COLUMNS) - set(actual))) +
                           '; unexpected=' + ','.join(sorted(set(actual) - set(EXPECTED_COLUMNS))))
    for name, (dtype, size, nullable, default_starts) in EXPECTED_COLUMNS.items():
        if name not in actual:
            continue
        got_type, length, precision, scale, is_nullable, default = actual[name]
        actual_size = (precision, scale) if dtype == 'numeric' else length if dtype in ('character', 'character varying') else None
        if (got_type, actual_size, is_nullable == 'YES') != (dtype, size, nullable):
            differences.append(name + ': type/length/precision/nullability mismatch')
        if default_starts is None:
            if default is not None:
                differences.append(name + ': unexpected DEFAULT')
        elif default is None or not default.startswith(default_starts):
            differences.append(name + ': wrong DEFAULT')

    if 'ma_du_doan_bien_dong' in actual:
        cur.execute("SELECT pg_get_serial_sequence('public.du_doan_bien_dong', 'ma_du_doan_bien_dong')")
        if cur.fetchone()[0] is None:
            differences.append('ma_du_doan_bien_dong: BIGSERIAL sequence ownership missing')

    cur.execute('''SELECT conname, contype, pg_get_constraintdef(oid)
                   FROM pg_catalog.pg_constraint
                   WHERE conrelid='public.du_doan_bien_dong'::regclass
                     AND contype IN ('p', 'f', 'u', 'c')''')
    constraints = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
    if set(constraints) != set(EXPECTED_CONSTRAINTS):
        differences.append('Constraints: missing=' + ','.join(sorted(set(EXPECTED_CONSTRAINTS) - set(constraints))) +
                           '; unexpected=' + ','.join(sorted(set(constraints) - set(EXPECTED_CONSTRAINTS))))
    for name, (kind, fragments) in EXPECTED_CONSTRAINTS.items():
        if name not in constraints:
            continue
        real_kind, definition = constraints[name]
        if real_kind != kind or any(token not in definition for token in fragments):
            differences.append(name + ': type/definition mismatch')
    cur.execute('''SELECT indexname, indexdef FROM pg_catalog.pg_indexes
                   WHERE schemaname=%s AND tablename=%s''', ('public', 'du_doan_bien_dong'))
    indexes = dict(cur.fetchall())
    expected_names = {'du_doan_bien_dong_pkey', 'du_doan_bien_dong_unique_key', INDEX_NAME}
    if set(indexes) != expected_names:
        differences.append('Indexes: missing=' + ','.join(sorted(expected_names - set(indexes))) +
                           '; unexpected=' + ','.join(sorted(set(indexes) - expected_names)))
    if INDEX_NAME in indexes:
        definition = re.sub(r'\s+', ' ', indexes[INDEX_NAME])
        if not re.search(r'\(ma_co_phieu, ngay_du_lieu DESC, ngay_tao DESC\)', definition):
            differences.append(INDEX_NAME + ': index key/order mismatch')
    return differences


def apply_migration(conn, *, execute=False, confirm_fn=input, out=print) -> int:
    """May run against a user-supplied connection; owns commit/rollback, not close."""
    if getattr(conn, 'autocommit', False):
        raise E10SchemaMismatch('Migration requires autocommit=False for safe ROLLBACK')
    sql = DDL.read_text(encoding='utf-8')
    existed = False
    try:
        out('PLAN: E10-only CREATE TABLE IF NOT EXISTS public.du_doan_bien_dong'
            ' (BIGSERIAL PK, co_phieu FK, UNIQUE, CHECKs), CREATE INDEX IF NOT EXISTS'
            ' idx_e10_vol_symbol_asof_created, and E10-only COMMENTs.')
        with conn.cursor() as cur:
            existed = _exists(cur)
            if existed:
                diffs = schema_differences(cur)
                if diffs:
                    raise E10SchemaMismatch('Existing E10 schema differs: ' + '; '.join(diffs))
            if execute:
                out('BACKUP REQUIRED: Create and check a full pg_dump BEFORE executing migration.')
                out('Migration creates ONLY the E10 table/index; no E02 schema changes.')
                confirmation = confirm_fn('Type BACKUP CONFIRMED E10 to commit: ')
                if confirmation != 'BACKUP CONFIRMED E10':
                    raise E10SchemaMismatch('Migration canceled: backup confirmation not supplied')
            else:
                out('DRY-RUN: full E10 DDL will execute and then ROLLBACK, without any commit.')
            cur.execute(sql)
            diffs = schema_differences(cur)
            if diffs:
                raise E10SchemaMismatch('E10 DDL post-check differs: ' + '; '.join(diffs))
            out('E10 schema/catalog validation: PASS')
        if execute:
            conn.commit()
            out('E10 --execute: COMMIT successful (additive E10 relation only).')
        else:
            conn.rollback()
            with conn.cursor() as cur:
                after = _exists(cur)
            conn.rollback()
            if after != existed:
                raise E10SchemaMismatch('DRY-RUN rollback verification FAILED: E10 table existence changed')
            if not existed:
                out('DRY-RUN: verified public.du_doan_bien_dong does NOT exist after rollback.')
            else:
                out('DRY-RUN: pre-existing E10 table remains; no schema change committed.')
        return 0
    except Exception:
        conn.rollback()
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='G3 E10 additive migration (DRY-RUN by default)')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--dry-run', action='store_true', help='Default: rollback all changes')
    group.add_argument('--execute', action='store_true', help='Require backup confirmation; then commit')
    opts = parser.parse_args(argv)
    try:
        from .config import connection
        conn = connection()
        try:
            return apply_migration(conn, execute=opts.execute)
        finally:
            conn.close()
    except (E10SchemaMismatch, FileNotFoundError) as exc:
        print(f'E10 MIGRATION STOP: {type(exc).__name__}: {exc}. Không có commit mới.', file=sys.stderr)
        return 2
    except Exception as exc:
        from .audit_e10_prices_g2a import safe_database_error
        print(f'E10 MIGRATION STOP: {type(exc).__name__}{safe_database_error(exc)}. Không có commit mới.',
              file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())