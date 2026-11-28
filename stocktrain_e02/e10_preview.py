"""E10 read-only PostgreSQL preview. No E02 dependency; does not save predictions.

Run from the parent of stocktrain_e02:
    python -B -m stocktrain_e02.e10_preview --symbol FPT --artifact PATH
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .e10_input_policy import E10_FINAL_CLOSE_AFTER, final_close_prices, source_names
from .e10_service import (
    E10ArtifactError, E10PriceError, SYMBOLS, artifact_path_from_environment,
    load_artifact, predict, _parse_date,
)

DISCLAIMER = (
    "Dự báo MỨC biến động 5 phiên tới; không cho biết chiều tăng/giảm hay xác suất sinh lời. "
    "research_status=dev_pass_unconfirmed: mới PASS trên fold phát triển, chưa xác nhận Fold 4. "
    "Preview không chứng minh nhất quán dữ liệu."
)


def fetch_price_rows(symbol, as_of, connection_factory):
    """Fetch at most 200 completed-date rows; independent read-only transaction.

    The SQL upper bound prevents access to prices after --as-of.
    The caller supplies config.connection; injected factory allows offline tests.
    """
    conn = connection_factory()
    try:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute(
                """SELECT g.ngay_giao_dich, g.gia_dong_cua, g.nguon
                   FROM public.gia_co_phieu AS g
                   JOIN public.co_phieu AS c ON c.ma_co_phieu = g.ma_co_phieu
                   WHERE c.ky_hieu = %s AND g.ngay_giao_dich <= %s
                   ORDER BY g.ngay_giao_dich DESC LIMIT 200""",
                (symbol, as_of),
            )
            records = cur.fetchall()
        return list(reversed(records))
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def preview_one(symbol, artifact, *, as_of, today, connection_factory, now=None) -> dict:
    rows = fetch_price_rows(symbol, as_of, connection_factory)
    dates, prices, raw_sources, excluded = final_close_prices(
        [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
        now=now, cutoff=E10_FINAL_CLOSE_AFTER)
    if excluded is not None:
        import logging
        logging.getLogger('stocktrain.e10.preview').warning(
            'E10 FINAL CLOSE HOLD %s: bỏ Close chưa chốt ngày=%s trước %s UTC+7; dùng phiên=%s',
            symbol, excluded, E10_FINAL_CLOSE_AFTER, dates[-1] if dates else 'none')
    if len(dates) < 61:
        raise E10PriceError(symbol + ": fewer than 61 Close sessions on or before as_of")
    result = predict(symbol, dates, prices, artifact, today=today)
    sources = source_names(raw_sources)
    if len(sources) > 1:
        result["warnings"].append({"code": "MIXED_PRICE_SOURCES", "sources": sources,
                                   "note": "Price source differs between observed sessions"})
    result["price_sources"] = sources
    result["disclaimer"] = DISCLAIMER
    return result


def _show_result(row):
    print(f"[{row['symbol']}] as_of={row['as_of']} trained_until={row['trained_until']} "
          f"research_status={row['research_status']}")
    print(f"  rv5={row['rv5']:.12f} rv20={row['rv20']:.12f} rv60={row['rv60']:.12f}")
    print(f"  pred_log={row['predicted_log_volatility']:.12f} "
          f"vol_daily={row['predicted_volatility']:.12f} "
          f"({100 * row['predicted_volatility']:.6f}%/ngày, chưa annualize)")
    print(f"  horizon={row['horizon']} is_stale={row['is_stale']} "
          f"input_close_count={row['input_close_count']}")
    print("  price_sources=" + json.dumps(row["price_sources"], ensure_ascii=False))
    print("  warnings=" + json.dumps(row["warnings"], ensure_ascii=False))
    print(DISCLAIMER)
    if row["is_stale"]:
        print(f"  E10 PREVIEW ERROR [{row['symbol']}]: stale price data (no DB write)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only E10 HAR_OLS preview; does not save DB predictions")
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--symbol", choices=SYMBOLS)
    options.add_argument("--all", action="store_true")
    parser.add_argument("--artifact", type=Path, default=artifact_path_from_environment())
    parser.add_argument("--json", action="store_true", help="Machine-readable preview")
    parser.add_argument("--as-of", metavar="YYYY-MM-DD", help="Use only sessions on/before this date")
    args = parser.parse_args(argv)
    try:
        artifact = load_artifact(args.artifact)
        local_today = datetime.now(timezone(timedelta(hours=7))).date()
        as_of = _parse_date(args.as_of) if args.as_of else local_today
        if as_of > local_today:
            raise E10PriceError("--as-of cannot be in the future")
    except (E10ArtifactError, E10PriceError) as exc:
        print(f"E10 PREVIEW STOP: {type(exc).__name__}: {exc}. Không có thay đổi DB.", file=sys.stderr)
        return 2
    try:
        from .config import connection
    except Exception as exc:
        print(f"E10 PREVIEW STOP: {type(exc).__name__}: unable to load DB configuration. "
              "Không có thay đổi DB.", file=sys.stderr)
        return 2
    symbols = SYMBOLS if args.all else (args.symbol,)
    predictions, errors = [], []
    for symbol in symbols:
        try:
            result = preview_one(symbol, artifact, as_of=as_of,
                                 today=local_today, connection_factory=connection)
            predictions.append(result)
            if result["is_stale"]:
                errors.append({"symbol": symbol, "error": "STALE_DATA", "detail": "Age exceeds 5 Mon-Fri days"})
            if not args.json:
                _show_result(result)
        except E10PriceError as exc:
            errors.append({"symbol": symbol, "error": type(exc).__name__, "detail": str(exc)})
            if not args.json:
                print(f"E10 PREVIEW ERROR [{symbol}]: {exc}. Không có thay đổi DB.", file=sys.stderr)
        except Exception as exc:
            # Same safe diagnostic mechanism as the G2a v2 audit.
            from .audit_e10_prices_g2a import safe_database_error
            errors.append({"symbol": symbol, "error": type(exc).__name__,
                           "detail": "Database error" + safe_database_error(exc)})
            if not args.json:
                print(f"E10 PREVIEW ERROR [{symbol}]: {type(exc).__name__}"
                      f"{safe_database_error(exc)}. Không có thay đổi DB.", file=sys.stderr)
    if args.json:
        print(json.dumps({"as_of_requested": as_of.isoformat(), "predictions": predictions,
                          "errors": errors, "disclaimer": DISCLAIMER,
                          "db_write": False}, ensure_ascii=False, indent=2))
    else:
        print("Preview only; PostgreSQL unchanged. " + DISCLAIMER)
        print(f"E10 preview summary: predictions={len(predictions)} errors={len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
