"""E10-only final-Close gate and metadata for exactly 61 inference sessions."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .config import E10_FINAL_CLOSE_AFTER

VN_TZ = timezone(timedelta(hours=7))


def source_names(sources):
    """Use only the inference window; Python None means JSON null / unknown."""
    cleaned = {(str(s).strip() if s is not None else None) or None for s in sources[-61:]}
    return sorted(s for s in cleaned if s is not None) + ([None] if None in cleaned else [])


def final_close_prices(dates, closes, sources, *, now=None, cutoff=None):
    """Drop today's LAST unconfirmed Close before the configured VN cutoff.

    Return (dates, closes, sources, excluded_date). Never modify caller's lists.
    """
    cutoff = E10_FINAL_CLOSE_AFTER if cutoff is None else cutoff
    match = re.fullmatch(r'([01][0-9]|2[0-3]):([0-5][0-9])', cutoff)
    if match is None:
        raise ValueError('E10_FINAL_CLOSE_AFTER must be HH:MM (00:00..23:59)')
    local_now = (now or datetime.now(VN_TZ)).astimezone(VN_TZ)
    if not (len(dates) == len(closes) == len(sources)):
        raise ValueError('E10 prices/dates/sources length mismatch')
    if not dates:
        return dates, closes, sources, None
    last = dates[-1]
    last_day = last.date() if isinstance(last, datetime) else (last if isinstance(last, date) else date.fromisoformat(last))
    threshold = local_now.replace(hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0)
    if last_day == local_now.date() and local_now < threshold:
        return dates[:-1], closes[:-1], sources[:-1], last_day
    return dates, closes, sources, None


def safe_e10_error(exc):
    """Safe error text: class + vetted pgcode, NEVER exception text/diag.

    Reuse G2a safe_database_error with a restricted diagnostic surrogate,
    because arbitrary PostgreSQL message_primary may contain unlabelled secrets.
    """
    from types import SimpleNamespace
    from .audit_e10_prices_g2a import safe_database_error
    pgcode = getattr(exc, 'pgcode', None)
    pgcode = pgcode if isinstance(pgcode, str) and re.fullmatch(r'[0-9A-Z]{5}', pgcode) else None
    if pgcode is not None:
        return type(exc).__name__ + safe_database_error(SimpleNamespace(pgcode=pgcode))
    return type(exc).__name__ + ': nội dung lỗi đã ẩn'
