"""G3 E10-only PostgreSQL repository. Use a NEW connection per save_prediction call.

Do not share a connection/transaction with E02. G3 does not schedule or invoke saves.
Policy A: immutable original; conflicting source/model values => warning, no overwrite.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .e10_service import (
    ARTIFACT_VERSION, EXPERIMENT_ID, PINNED_ARTIFACT_SHA256,
    RESEARCH_STATUS, SYMBOLS, VOLATILITY_UNIT,
)

_NUMERIC_QUANTUM = Decimal('0.000000000001')
_HASH = re.compile(r'^[0-9a-f]{64}$')
_MAX_HISTORY = 200
_LOGGER = logging.getLogger(__name__)
_UNIQUE_COLS = ('ma_co_phieu', 'ngay_du_lieu', 'so_phien_du_bao',
                'experiment_id', 'ten_mo_hinh', 'phien_ban_artifact')
_NUMERIC_INPUTS = (
    ('rv5', 'rv5'), ('rv20', 'rv20'), ('rv60', 'rv60'),
    ('gia_tri_log_du_doan', 'predicted_log_volatility'),
    ('bien_dong_du_doan', 'predicted_volatility'),
)
_INSERT_COLUMNS = (
    'ma_co_phieu', 'ngay_du_lieu', 'so_phien_du_bao', 'ten_mo_hinh',
    'phien_ban_artifact', 'experiment_id', 'rv5', 'rv20', 'rv60',
    'gia_tri_log_du_doan', 'bien_dong_du_doan', 'don_vi', 'research_status',
    'trang_thai', 'nguon_gia', 'source_sha256', 'artifact_sha256',
    'ngay_huan_luyen_den', 'canh_bao',
)
# These identifiers are all constants; never interpolated from user input.
_INSERT = """INSERT INTO public.du_doan_bien_dong
    (ma_co_phieu, ngay_du_lieu, so_phien_du_bao, ten_mo_hinh,
     phien_ban_artifact, experiment_id, rv5, rv20, rv60,
     gia_tri_log_du_doan, bien_dong_du_doan, don_vi, research_status,
     trang_thai, nguon_gia, source_sha256, artifact_sha256,
     ngay_huan_luyen_den, canh_bao)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
    ON CONFLICT (ma_co_phieu, ngay_du_lieu, so_phien_du_bao, experiment_id,
                 ten_mo_hinh, phien_ban_artifact)
    DO NOTHING RETURNING ma_du_doan_bien_dong"""
_EXISTING = """SELECT ma_du_doan_bien_dong, rv5, rv20, rv60,
    gia_tri_log_du_doan, bien_dong_du_doan, don_vi, research_status,
    trang_thai, nguon_gia, source_sha256, artifact_sha256,
    ngay_huan_luyen_den, canh_bao
    FROM public.du_doan_bien_dong
    WHERE ma_co_phieu=%s AND ngay_du_lieu=%s AND so_phien_du_bao=%s
      AND experiment_id=%s AND ten_mo_hinh=%s AND phien_ban_artifact=%s"""
_READ = """SELECT c.ky_hieu, d.ngay_du_lieu, d.so_phien_du_bao, d.ten_mo_hinh,
    d.experiment_id, d.bien_dong_du_doan, d.gia_tri_log_du_doan,
    d.don_vi, d.ngay_huan_luyen_den, d.ngay_tao, d.research_status,
    d.phien_ban_artifact, d.artifact_sha256, d.source_sha256,
    d.rv5, d.rv20, d.rv60, d.canh_bao, d.trang_thai, d.nguon_gia
    FROM public.du_doan_bien_dong AS d
    JOIN public.co_phieu AS c ON c.ma_co_phieu = d.ma_co_phieu
    WHERE c.ky_hieu = %s
    ORDER BY d.ngay_du_lieu DESC, d.ngay_tao DESC, d.ma_du_doan_bien_dong DESC
    LIMIT %s"""


class E10RepositoryError(ValueError):
    """Invalid prediction or unsupported symbol (no credentials in message)."""


class E10StaleError(E10RepositoryError):
    """Stale input cannot be saved as a current E10 prediction."""


def _date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        raise E10RepositoryError(name + ' must be DATE, not datetime')
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise E10RepositoryError(name + ' must be YYYY-MM-DD')
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise E10RepositoryError(name + ' must be YYYY-MM-DD') from exc
    if parsed.isoformat() != value:
        raise E10RepositoryError(name + ' must be YYYY-MM-DD')
    return parsed


def _hash(value: Any, field: str) -> str:
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise E10RepositoryError('Invalid ' + field + ' (required: 64 lowercase hex)')
    return value


def _quantize(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise E10RepositoryError('Invalid numeric ' + field)
    try:
        v = float(value)
        if not math.isfinite(v):
            raise E10RepositoryError('Nonfinite numeric ' + field)
        result = Decimal(repr(v)).quantize(_NUMERIC_QUANTUM)
        if len(result.as_tuple().digits) - result.as_tuple().exponent > 40:
            raise E10RepositoryError('Numeric out of range: ' + field)
        return result
    except (TypeError, ValueError, OverflowError, InvalidOperation) as exc:
        if isinstance(exc, E10RepositoryError):
            raise
        raise E10RepositoryError('Invalid numeric ' + field) from exc


def _checked_result(result: dict) -> dict:
    if not isinstance(result, dict):
        raise E10RepositoryError('Prediction must be a dict')
    symbol = result.get('symbol')
    if symbol not in SYMBOLS:
        raise E10RepositoryError('Unsupported E10 symbol')
    if result.get('is_stale') is True:
        raise E10StaleError(symbol + ': stale prediction was rejected')
    if result.get('is_stale') is not False:
        raise E10RepositoryError('is_stale must be explicitly False')
    if (result.get('model_name') != 'HAR_OLS' or result.get('horizon') != 5
            or isinstance(result.get('horizon'), bool)
            or result.get('research_status') != RESEARCH_STATUS):
        raise E10RepositoryError('E10 model/horizon/research_status mismatch')
    if (result.get('artifact_version') != ARTIFACT_VERSION
            or result.get('experiment_id') != EXPERIMENT_ID
            or result.get('volatility_unit') != VOLATILITY_UNIT):
        raise E10RepositoryError('E10 artifact metadata/unit mismatch')
    source_hash = _hash(result.get('source_close_sha256'), 'source_close_sha256')
    artifact_hash = _hash(result.get('artifact_sha256'), 'artifact_sha256')
    if artifact_hash != PINNED_ARTIFACT_SHA256:
        raise E10RepositoryError('E10 artifact not pinned/approved')
    values = {db: _quantize(result.get(key), key) for db, key in _NUMERIC_INPUTS}
    if values['bien_dong_du_doan'] < 0:
        raise E10RepositoryError('Negative predicted volatility')
    date_input = _date(result.get('as_of'), 'as_of')
    trained_until = _date(result.get('trained_until'), 'trained_until')
    if trained_until > date_input:
        raise E10RepositoryError('trained_until cannot follow as_of')
    warnings = result.get('warnings')
    if not isinstance(warnings, list):
        raise E10RepositoryError('warnings must be a list')
    # JSON serialization also checks that warnings have no non-JSON objects.
    try:
        json_warnings = json.dumps(warnings, ensure_ascii=False, allow_nan=False, sort_keys=True)
    except (ValueError, TypeError) as exc:
        raise E10RepositoryError('Invalid warnings JSON') from exc
    srcs = result.get('price_sources')
    if srcs is None or srcs == [] or srcs == [None]:
        source = None
    elif isinstance(srcs, list) and len(srcs) == 1 and isinstance(srcs[0], str):
        source = srcs[0].strip() or None
    elif isinstance(srcs, list) and len(srcs) > 1 and all(s is None or isinstance(s, str) for s in srcs):
        source = None  # MIXED_PRICE_SOURCES stays in warnings
    else:
        raise E10RepositoryError('price_sources must be a list')
    if source is not None and len(source) > 30:
        raise E10RepositoryError('Price source longer than 30 characters')
    return {
        'symbol': symbol, 'ngay_du_lieu': date_input, 'ngay_huan_luyen_den': trained_until,
        'source_sha256': source_hash, 'artifact_sha256': artifact_hash,
        'nguon_gia': source, 'canh_bao': json_warnings, 'warnings': warnings,
        **values,
    }


def fetch_closes(conn, symbol, as_of, limit=200):
    """SELECT-only read via caller's independent connection; rollback read transaction.

    Like e10_preview.fetch_price_rows, but accepts the connection explicitly.
    Never pass this READ ONLY connection to save_prediction; open a fresh write
    connection for each E10 symbol, separate from E02 connections.
    """
    if symbol not in SYMBOLS:
        raise E10RepositoryError('Unsupported E10 symbol')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 61 <= limit <= 200:
        raise E10RepositoryError('limit must be 61..200')
    until = _date(as_of, 'as_of')
    try:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute('''SELECT g.ngay_giao_dich, g.gia_dong_cua, g.nguon
                FROM public.gia_co_phieu AS g
                JOIN public.co_phieu AS c ON c.ma_co_phieu=g.ma_co_phieu
                WHERE c.ky_hieu=%s AND g.ngay_giao_dich<=%s
                ORDER BY g.ngay_giao_dich DESC LIMIT %s''', (symbol, until, limit))
            rows = cur.fetchall()
        rows.reverse()
        return ([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows])
    finally:
        conn.rollback()


def save_prediction(conn, result: dict) -> dict:
    """ONE symbol / ONE transaction. Immutable key, atomic INSERT or inspect.

    On equal existing values returns unchanged; on ANY changed material value
    returns conflict and logs WARNING (never UPDATE). Caller must pass a new,
    writable E10-only connection and close it separately after this call.
    """
    try:
        if getattr(conn, 'autocommit', False):
            raise E10RepositoryError('E10 save requires autocommit=False')
        p = _checked_result(result)
        with conn.cursor() as cur:
            cur.execute('SELECT ma_co_phieu FROM public.co_phieu WHERE ky_hieu=%s', (p['symbol'],))
            symbol_row = cur.fetchone()
            if symbol_row is None:
                raise E10RepositoryError('Symbol not found in co_phieu')
            symbol_id = int(symbol_row[0])
            values = (
                symbol_id, p['ngay_du_lieu'], 5, 'HAR_OLS', ARTIFACT_VERSION,
                EXPERIMENT_ID, p['rv5'], p['rv20'], p['rv60'],
                p['gia_tri_log_du_doan'], p['bien_dong_du_doan'], VOLATILITY_UNIT,
                RESEARCH_STATUS, 'OK', p['nguon_gia'], p['source_sha256'],
                p['artifact_sha256'], p['ngay_huan_luyen_den'], p['canh_bao'],
            )
            cur.execute(_INSERT, values)
            inserted = cur.fetchone()
            if inserted is not None:
                prediction_id = int(inserted[0])
                outcome = {'status': 'inserted', 'id': prediction_id}
            else:
                unique_values = (symbol_id, p['ngay_du_lieu'], 5, EXPERIMENT_ID,
                                 'HAR_OLS', ARTIFACT_VERSION)
                cur.execute(_EXISTING, unique_values)
                old = cur.fetchone()
                if old is None:
                    raise E10RepositoryError('Conflict row vanished; retry the transaction')
                keys = ('id', 'rv5', 'rv20', 'rv60', 'gia_tri_log_du_doan',
                        'bien_dong_du_doan', 'don_vi', 'research_status', 'trang_thai',
                        'nguon_gia', 'source_sha256', 'artifact_sha256',
                        'ngay_huan_luyen_den', 'canh_bao')
                existing = dict(zip(keys, old))
                expected = dict(zip(_INSERT_COLUMNS, values))
                # For a repeated run, require ALL persisted fields to agree.
                different = [key for key in keys[1:] if (
                    (Decimal(str(existing[key])) != expected[key] if key in dict(_NUMERIC_INPUTS)
                     else (existing[key] != p['warnings'] if key == 'canh_bao'
                           else existing[key] != expected[key]))
                )]
                if not different:
                    outcome = {'status': 'unchanged', 'id': int(existing['id'])}
                else:
                    outcome = {
                        'status': 'conflict', 'id': int(existing['id']),
                        'existing_source_sha256': existing['source_sha256'],
                        'incoming_source_sha256': p['source_sha256'],
                        'existing_artifact_sha256': existing['artifact_sha256'],
                        'incoming_artifact_sha256': p['artifact_sha256'],
                        'differing_fields': different,
                    }
                    _LOGGER.warning('E10 CONFLICT symbol=%s as_of=%s fields=%s; kept original',
                                    p['symbol'], p['ngay_du_lieu'], ','.join(different))
        conn.commit()
        return outcome
    except Exception:
        conn.rollback()
        raise


def _api_record(row) -> dict:
    fields = ('symbol', 'as_of', 'horizon', 'model_name', 'experiment_id',
              'predicted_volatility', 'predicted_log_volatility', 'volatility_unit',
              'trained_until', 'created_at', 'research_status', 'artifact_version',
              'artifact_sha256', 'source_sha256', 'rv5', 'rv20', 'rv60',
              'warnings', 'status', 'price_source')
    data = dict(zip(fields, row))
    for key in ('as_of', 'trained_until', 'created_at'):
        if data[key] is not None:
            data[key] = data[key].isoformat()
    for key in ('predicted_volatility', 'predicted_log_volatility', 'rv5', 'rv20', 'rv60'):
        data[key] = float(data[key])
    if isinstance(data['warnings'], str):
        data['warnings'] = json.loads(data['warnings'])
    return data


def get_history(conn, symbol, limit=30) -> list:
    """SELECT-only history, does not commit; caller owns connection lifecycle."""
    if symbol not in SYMBOLS:
        raise E10RepositoryError('Unsupported E10 symbol')
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > _MAX_HISTORY:
        raise E10RepositoryError('limit must be 1..200')
    try:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute(_READ, (symbol, limit))
            return [_api_record(row) for row in cur.fetchall()]
    finally:
        conn.rollback()


def get_latest(conn, symbol):
    """Read newest E10 row; return None when no result, without altering E02."""
    rows = get_history(conn, symbol, limit=1)
    return rows[0] if rows else None
