"""G4: điều phối E10 (HAR_OLS, dự báo BIẾN ĐỘNG 5 phiên) sau E02 trong daily_pipeline.

Nguyên tắc:
- Chỉ được nạp khi E10_ENABLED=true (daily_pipeline import lười).
- Độc lập E02: không import repository/model_service của E02, không dùng chung connection/transaction.
- Mỗi mã: 1 connection ĐỌC riêng (đóng ngay) + 1 connection GHI riêng (đóng ngay).
- run_e10_stage KHÔNG raise vì lỗi E10 (artifact, DB, giá, stale, conflict...). Chỉ log 'E10 FAILED'.
- Chính sách xung đột A: bản đầu được giữ, không ghi đè.
- Biến động KHÔNG phải predicted_return và không phải xác suất tăng/giảm; luôn kèm research_status.
"""
from __future__ import annotations

import logging
from datetime import datetime

from . import e10_repository as repo
from . import e10_service as svc
from .e10_input_policy import VN_TZ, E10_FINAL_CLOSE_AFTER, final_close_prices, source_names, safe_e10_error

log = logging.getLogger('stocktrain.daily.e10')

_MIN_CLOSES = 61


def _describe(exc: Exception) -> str:
    """Never emit raw exception text, including for unexpected import/DB errors."""
    return safe_e10_error(exc)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:  # đóng connection không được làm hỏng vòng lặp
        log.warning('E10: không đóng được connection (bỏ qua)')


def _process_symbol(symbol, artifact, connection_factory, today, now) -> str:
    """Trả về: inserted | unchanged | conflict | stale. Lỗi => raise (do caller đếm 'failed')."""
    read_conn = connection_factory()
    try:
        dates, closes, sources = repo.fetch_closes(read_conn, symbol, today)
    finally:
        _close(read_conn)
    dates, closes, sources, excluded = final_close_prices(
        dates, closes, sources, now=now, cutoff=E10_FINAL_CLOSE_AFTER)
    if excluded is not None:
        log.warning('E10 FINAL CLOSE HOLD %s: bỏ Close chưa chốt ngày=%s trước %s UTC+7; dùng phiên=%s',
                    symbol, excluded, E10_FINAL_CLOSE_AFTER, dates[-1] if dates else 'none')
    if len(dates) < _MIN_CLOSES:
        raise svc.E10PriceError(f'{symbol}: chỉ có {len(dates)} phiên Close, cần >= {_MIN_CLOSES}')
    result = svc.predict(symbol, dates, closes, artifact, today=today)
    names = source_names(sources)
    if len(names) > 1:
        result['warnings'].append({'code': 'MIXED_PRICE_SOURCES', 'sources': names,
                                   'note': 'Price source differs between observed sessions'})
    result['price_sources'] = names
    if result['is_stale']:
        log.warning('E10 FAILED %s: dữ liệu giá cũ (stale) as_of=%s; không ghi DB', symbol, result['as_of'])
        return 'stale'
    write_conn = connection_factory()  # connection GHI riêng cho từng mã, không phải của E02
    try:
        outcome = repo.save_prediction(write_conn, result)
    finally:
        _close(write_conn)
    status = outcome['status']
    msg = ('E10 %s: %s as_of=%s predicted_volatility=%.6f (RMS log-return/ngày, chưa annualize) '
           'research_status=%s')
    args = (symbol, status, result['as_of'], result['predicted_volatility'], result['research_status'])
    if status == 'conflict':
        log.warning(msg + '; giữ bản đầu, không ghi đè; fields=%s', *args,
                    ','.join(outcome.get('differing_fields', [])))
    else:
        log.info(msg, *args)
    return status


def run_e10_stage(symbols, connection_factory, *, today=None, artifact_path=None, now=None) -> dict:
    """Chạy E10 cho từng mã. Không bao giờ raise vì lỗi E10; trả về bản tóm tắt."""
    counts = {'inserted': 0, 'unchanged': 0, 'conflict': 0, 'stale': 0, 'failed': 0}
    summary = {'artifact_loaded': False, 'counts': counts, 'symbols': {},
               'research_status': svc.RESEARCH_STATUS}
    try:
        artifact = svc.load_artifact(artifact_path or svc.artifact_path_from_environment())
    except Exception as exc:
        log.error('E10 FAILED: không nạp được artifact (%s); bỏ qua toàn bộ E10, E02 không bị ảnh hưởng',
                  _describe(exc))
        for symbol in symbols:
            summary['symbols'][symbol] = 'skipped'
        counts['failed'] = len(tuple(symbols))
        log.info('E10 SUMMARY: inserted=0 unchanged=0 conflict=0 stale=0 failed=%d; research_status=%s',
                 counts['failed'], svc.RESEARCH_STATUS)
        return summary
    summary['artifact_loaded'] = True
    local_now = (now or datetime.now(VN_TZ)).astimezone(VN_TZ)
    local_today = today or local_now.date()
    for symbol in symbols:
        try:
            status = _process_symbol(symbol, artifact, connection_factory, local_today, local_now)
        except Exception as exc:
            status = 'failed'
            log.error('E10 FAILED %s: %s; E02 không bị ảnh hưởng', symbol, _describe(exc))
        summary['symbols'][symbol] = status
        counts[status] += 1
    log.info('E10 SUMMARY: inserted=%d unchanged=%d conflict=%d stale=%d failed=%d; research_status=%s',
             counts['inserted'], counts['unchanged'], counts['conflict'], counts['stale'],
             counts['failed'], svc.RESEARCH_STATUS)
    return summary
