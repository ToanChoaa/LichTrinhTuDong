"""Task Scheduler entrypoint: fetch -> verify -> predict -> store; no training."""
from __future__ import annotations
import logging
import sys
from datetime import datetime
from pathlib import Path
from .config import connection, ENABLE_MODELS, SYMBOLS, E10_ENABLED
from .model_service import run_symbol, manifest_info
from .repository import persist_batch

LOG_DIR = Path(__file__).resolve().parent / 'logs'
LOG_DIR.mkdir(exist_ok=True)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
    handlers=[logging.StreamHandler(), logging.FileHandler(LOG_DIR/f'daily_{datetime.now():%Y%m%d}.log', encoding='utf-8')])
log = logging.getLogger('stocktrain.daily')


def _run_e10_after_e02():
    """G4: E10 chạy SAU khi E02 đã commit và đóng connection; lỗi E10 không bao giờ lan ra ngoài."""
    try:
        from .e10_pipeline import run_e10_stage  # lazy: cờ tắt thì không nạp numpy/E10
        run_e10_stage(SYMBOLS, connection)
    except Exception as exc:
        from .e10_input_policy import safe_e10_error
        log.error('E10 FAILED: lỗi ngoài dự kiến %s; E02 không bị ảnh hưởng',
                  safe_e10_error(exc))


def main():
    manifest, digest = manifest_info()
    log.info('Bundle %s hash %s, models: %s', manifest['experiment_id'], digest[:12], ENABLE_MODELS)
    # import fetch only here, to avoid requiring vnstock for API requests
    from .safe_fetch import main as fetch_main
    log.info('Bắt đầu cập nhật thị trường qua script đã có')
    fetch_main()  # Reuses legacy fetch functions; raises on any symbol failure.
    log.info('Cập nhật hoàn tất, bắt đầu dự báo từ PostgreSQL')
    conn = connection()
    failed = []
    try:
        for symbol in SYMBOLS:
            try:
                batch = run_symbol(conn, symbol, ENABLE_MODELS)
                counts = persist_batch(conn, batch)
                log.info('%s: %s; ngày %s', symbol, counts, batch[0]['as_of'])
            except Exception as exc:
                conn.rollback()
                failed.append(symbol)
                log.exception('Dừng dự báo mã %s: %s', symbol, exc)
    finally:
        conn.close()
    if E10_ENABLED:
        # Đặt TRƯỚC 'raise' bên dưới để E10 vẫn chạy khi có mã E02 lỗi; exit code E02 giữ nguyên.
        _run_e10_after_e02()
    if failed:
        raise RuntimeError('Có mã lỗi, job chưa hoàn thành: '+', '.join(failed))
    log.info('DỰ BÁO HOÀN THÀNH 5 MÃ; không train lại bất cứ model nào')

if __name__ == '__main__':
    try:
        main()
    except Exception:
        log.exception('DAILY PIPELINE FAILED')
        sys.exit(1)
