"""G5: E10 persisted-volatility GET endpoints; no inference or SQL in this module.

The database repository owns SELECT-only transactions; this Blueprint owns
input validation, response formatting and the caller-side connection lifetime.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from . import config, e10_repository
from .e10_input_policy import safe_e10_error


_LOGGER = logging.getLogger(__name__)
_VN_TZ = timezone(timedelta(hours=7))
e10_bp = Blueprint('e10_volatility', __name__, url_prefix='/api/volatility')

_META = {
    'research_status': 'dev_pass_unconfirmed',
    'note': 'Dự báo MỨC biến động 5 phiên tới; không cho biết chiều tăng/giảm hay xác suất sinh lời. Mới PASS trên fold phát triển, chưa xác nhận Fold 4.',
}

# Fixed whitelist: never leak repository-internal columns or conflict details.
_RECORD_KEYS = (
    'symbol', 'as_of', 'horizon', 'model_name', 'experiment_id',
    'predicted_volatility', 'predicted_log_volatility', 'volatility_unit',
    'trained_until', 'created_at', 'research_status', 'artifact_version',
    'artifact_sha256', 'source_sha256', 'rv5', 'rv20', 'rv60', 'warnings',
    'price_source', 'record_status', 'age_weekdays', 'is_stale', 'stale_basis',
)


def _today_vn() -> date:
    """Today's calendar date in Vietnam (UTC+7); replaceable in tests."""
    return datetime.now(_VN_TZ).date()


def _age_weekdays(as_of: date, today: date) -> int:
    """Count Mon-Fri dates d with as_of < d <= today, or 0 if as_of >= today.

    Saturdays/Sundays do not count; public holidays and stock-exchange
    closures ARE counted when they fall on Mon-Fri. This is solely a
    mon_fri_heuristic, not an exchange trading-session calendar.
    """
    if as_of >= today:
        return 0
    days = (today - as_of).days
    weeks, remainder = divmod(days, 7)
    return weeks * 5 + sum(
        (as_of + timedelta(days=offset)).weekday() < 5
        for offset in range(1, remainder + 1)
    )


def _symbol_or_error():
    symbol = request.args.get('symbol', '').strip().upper()
    if symbol not in config.SYMBOLS:
        return None, (jsonify({'error': 'symbol phải thuộc FPT, HPG, VCB, VNM, SSI'}), 400)
    return symbol, None


def _limit_or_error():
    raw = request.args.get('limit', '30')
    if not raw.isascii() or not raw.isdigit():
        return None, (jsonify({'error': 'limit phải là số nguyên trong khoảng 1..200'}), 400)
    try:
        limit = int(raw)
    except ValueError:
        return None, (jsonify({'error': 'limit phải là số nguyên trong khoảng 1..200'}), 400)
    if not 1 <= limit <= 200:
        return None, (jsonify({'error': 'limit phải là số nguyên trong khoảng 1..200'}), 400)
    return limit, None


def _to_output(saved: dict, today: date) -> dict:
    # The repository supplies ISO dates and floats; keep stored warnings intact.
    age = _age_weekdays(date.fromisoformat(saved['as_of']), today)
    record = {key: saved[key] for key in _RECORD_KEYS
              if key not in ('record_status', 'age_weekdays', 'is_stale', 'stale_basis')}
    record['record_status'] = saved['status']
    record['age_weekdays'] = age
    record['is_stale'] = age > 5
    record['stale_basis'] = 'mon_fri_heuristic'
    return record


def _empty(reason: str):
    return jsonify({'count': 0, 'predictions': [], 'reason': reason, 'meta': _META})


def _fetch(symbol: str, *, latest: bool, limit: int = 30):
    try:
        conn = config.connection()
        try:
            if latest:
                item = e10_repository.get_latest(conn, symbol)
                rows = [] if item is None else [item]
            else:
                rows = e10_repository.get_history(conn, symbol, limit)
        finally:
            conn.close()
        if not rows:
            return _empty('NO_E10_PREDICTION')
        today = _today_vn()
        predictions = [_to_output(row, today) for row in rows]
        return jsonify({'count': len(predictions), 'predictions': predictions, 'meta': _META})
    except Exception as exc:
        if getattr(exc, 'pgcode', None) == '42P01':
            return _empty('E10_TABLE_NOT_FOUND')
        # Use G4's vetted safe formatter; fallback only if its optional audit
        # dependency itself is unavailable. Never emit original exception text.
        try:
            safe_detail = safe_e10_error(exc)
        except Exception:
            safe_detail = type(exc).__name__
        _LOGGER.error('E10 API database/read failure: %s', safe_detail)
        return jsonify({'error': 'database_unavailable'}), 503


@e10_bp.get('/latest')
def volatility_latest():
    symbol, error = _symbol_or_error()
    if error is not None:
        return error
    return _fetch(symbol, latest=True)


@e10_bp.get('/history')
def volatility_history():
    symbol, error = _symbol_or_error()
    if error is not None:
        return error
    limit, error = _limit_or_error()
    if error is not None:
        return error
    return _fetch(symbol, latest=False, limit=limit)
