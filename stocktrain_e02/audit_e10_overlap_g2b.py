"""G2b overlap audit: Colab Close CSV vs PostgreSQL, read-only.

Place next to audit_e10_prices_g2a.py in stocktrain_e02; run from its parent:
 python -B -m stocktrain_e02.audit_e10_overlap_g2b --colab-csv CSV --artifact JSON --output-dir DIR

Reads only SELECT under READ ONLY, REPEATABLE READ; always ROLLBACK and close.
Uses only Python standard library and existing G2a v2 helper routines.
Does not adjust/scale prices, train, or write to PostgreSQL.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .audit_e10_prices_g2a import (
    SYMBOLS, PINNED_ARTIFACT_SHA256, parse_artifact,
    compute_rv_features, numeric_close_valid, safe_database_error,
)

AUDIT_VERSION = "G2b_overlap_read_only_v1"
DEFAULT_END = date(2026, 9, 11)


def iso_date(value):
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid YYYY-MM-DD date") from exc


def validate_tolerance(value, option):
    try:
        n = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {option} tolerance") from exc
    if not n.is_finite() or n < 0:
        raise ValueError(f"{option} must be finite and nonnegative")
    return n


def verify_sidecar(path: Path):
    """SHA-256 of exact file bytes; validates filename token when present."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    sidecar = Path(str(path) + ".sha256")
    fields = sidecar.read_text(encoding="utf-8-sig").strip().split()
    if not fields or fields[0].lower() != digest:
        raise ValueError("Colab CSV SHA-256 sidecar missing or mismatch: STOP")
    if len(fields) >= 2 and fields[1].lstrip("* ") != path.name:
        raise ValueError("Colab CSV sidecar filename mismatch: STOP")
    return digest


def read_colab_csv(path: Path):
    """No scaling/rounding: validates dates, positive finite numeric values, duplicates, order."""
    by_symbol = {s: {} for s in SYMBOLS}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rd = csv.DictReader(handle)
        if rd.fieldnames != ["symbol", "date", "close"]:
            raise ValueError("Colab CSV must have exactly symbol,date,close columns")
        last_seen = {s: None for s in SYMBOLS}
        for n, row in enumerate(rd, 2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"Malformed Colab CSV line {n}")
            sym = row["symbol"]
            if sym not in by_symbol:
                raise ValueError(f"Unsupported symbol in Colab CSV line {n}")
            d = iso_date(row["date"])
            if not numeric_close_valid(row["close"]):
                raise ValueError(f"Invalid Colab Close line {n}")
            if last_seen[sym] is not None and d <= last_seen[sym]:
                raise ValueError(f"Unsorted or duplicate Colab dates for {sym} at line {n}")
            last_seen[sym] = d
            by_symbol[sym][d] = Decimal(row["close"])
    if any(not by_symbol[s] for s in SYMBOLS):
        raise ValueError("Colab CSV missing one or more required symbols")
    return by_symbol


def fetch_db_records(connection_factory):
    """Only SELECT; all relevant DB dates including rows later than --end."""
    conn = connection_factory()
    try:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with conn.cursor() as cur:
            cur.execute("""SELECT c.ky_hieu, g.ngay_giao_dich, g.gia_dong_cua
                           FROM public.co_phieu AS c
                           JOIN public.gia_co_phieu AS g ON g.ma_co_phieu = c.ma_co_phieu
                           WHERE c.ky_hieu = ANY(%s)
                           ORDER BY c.ky_hieu, g.ngay_giao_dich""", (list(SYMBOLS),))
            rows = cur.fetchall()
            cur.execute("""SELECT ky_hieu FROM public.co_phieu
                           WHERE ky_hieu = ANY(%s) ORDER BY ky_hieu""", (list(SYMBOLS),))
            stocks = cur.fetchall()
        return rows, stocks
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def index_db_records(records):
    by_symbol = {s: {} for s in SYMBOLS}
    for sym, raw_date, value in records:
        if sym not in by_symbol:
            continue
        d = iso_date(raw_date)
        if d in by_symbol[sym]:
            raise ValueError(f"Duplicate DB date for {sym} on {d.isoformat()}")
        if not numeric_close_valid(value):
            raise ValueError(f"Invalid DB Close for {sym} on {d.isoformat()}")
        by_symbol[sym][d] = Decimal(str(value))
    return by_symbol


def worst(metric, value, day):
    if metric["date"] is None or value > metric["max_abs_diff"]:
        metric["max_abs_diff"] = value
        metric["date"] = day.isoformat()


def blank_metric():
    return {"max_abs_diff": None, "date": None}


def audit_symbol(symbol, db_all, colab_all, artifact, start, end, close_atol, feature_atol):
    db = {d: p for d, p in db_all.items() if start <= d <= end}
    cb = {d: p for d, p in colab_all.items() if start <= d <= end}
    ddays, cdays = sorted(db), sorted(cb)
    ds, cs = set(ddays), set(cdays)
    only_cb = sorted(cs - ds)
    only_db = sorted(ds - cs)
    common = sorted(ds & cs)
    close_mismatches = []
    close_match = 0
    ratio_points = []
    for d in common:
        difference = abs(db[d] - cb[d])
        if difference <= close_atol:
            close_match += 1
        else:
            close_mismatches.append({"date": d.isoformat(), "db_close": str(db[d]),
                                     "colab_close": str(cb[d]), "abs_diff": str(difference)})
        ratio_points.append((d, float(db[d] / cb[d])))
    max_close = max((abs(db[d] - cb[d]) for d in common), default=None)
    ratio_min = min((v for _, v in ratio_points), default=None)
    ratio_max = max((v for _, v in ratio_points), default=None)
    constant_scale = (ratio_min is not None and (ratio_max - ratio_min) <= 1e-9 * ratio_max)
    ratio_changes = []
    for (d0, v0), (d1, v1) in zip(ratio_points, ratio_points[1:]):
        if abs(v1 - v0) > 1e-6:
            ratio_changes.append({"date": d1.isoformat(), "previous_date": d0.isoformat(),
                                  "previous_ratio": v0, "ratio": v1, "delta": v1 - v0})

    # Compare log returns only for pairs adjacent in BOTH actual observed date sequences.
    index_db = {d: i for i, d in enumerate(ddays)}
    index_cb = {d: i for i, d in enumerate(cdays)}
    ret = blank_metric()
    ret["max_abs_diff"] = None
    ret_count = 0
    for before, after in zip(common, common[1:]):
        if index_db[after] != index_db[before] + 1 or index_cb[after] != index_cb[before] + 1:
            continue
        diff = abs((math.log(float(db[after])) - math.log(float(db[before]))) -
                   (math.log(float(cb[after])) - math.log(float(cb[before]))))
        ret_count += 1
        worst(ret, diff, after)

    coeff = artifact["per_symbol"][symbol]
    if coeff.get("features") != ["rv5", "rv20", "rv60"] or len(coeff.get("coef", [])) != 3:
        raise ValueError(f"{symbol}: invalid artifact coefficients")
    coef = [float(x) for x in coeff["coef"]]
    intercept = float(coeff["intercept"])
    if not all(math.isfinite(x) for x in [intercept, *coef]):
        raise ValueError(f"{symbol}: nonfinite coefficients")
    measures = {k: blank_metric() for k in ("rv5", "rv20", "rv60", "pred_log", "vol_daily")}
    feature_count = 0
    feature_dates = []
    # All as_of with last 61 observed dates identical in both sources AND inside overlap.
    for d in common:
        ib, ic = index_db[d], index_cb[d]
        if ib < 60 or ic < 60:
            continue
        win_db = ddays[ib - 60:ib + 1]
        win_cb = cdays[ic - 60:ic + 1]
        if win_db != win_cb:
            continue
        _, db_feat = compute_rv_features([db[x] for x in win_db])
        _, cb_feat = compute_rv_features([cb[x] for x in win_cb])
        db_pred = intercept + sum(coef[i] * db_feat[f"rv{k}"] for i, k in enumerate((5,20,60)))
        cb_pred = intercept + sum(coef[i] * cb_feat[f"rv{k}"] for i, k in enumerate((5,20,60)))
        db_vol, cb_vol = math.exp(db_pred) - 1e-4, math.exp(cb_pred) - 1e-4
        if not all(math.isfinite(x) for x in [db_pred, cb_pred, db_vol, cb_vol]):
            raise ValueError(f"{symbol}: nonfinite forecast at {d.isoformat()}")
        values = {**{f"rv{k}": abs(db_feat[f"rv{k}"] - cb_feat[f"rv{k}"]) for k in (5,20,60)},
                  "pred_log": abs(db_pred - cb_pred), "vol_daily": abs(db_vol - cb_vol)}
        for key, value in values.items():
            worst(measures[key], value, d)
        feature_dates.append(d.isoformat())
        feature_count += 1

    # Prevent a vacuous PASS where no 61-close common windows exist.
    feature_match = (feature_count > 0 and all(v["max_abs_diff"] is not None and
                    v["max_abs_diff"] <= float(feature_atol) for v in measures.values()))
    dates_equal = bool(ddays) and bool(cdays) and not only_cb and not only_db
    price_exact = dates_equal and not close_mismatches
    if price_exact and feature_match:
        status = "EXACT"
    elif dates_equal and close_mismatches and constant_scale and feature_match and (ret["max_abs_diff"] is not None and ret["max_abs_diff"] <= float(feature_atol)):
        status = "SCALED_CONSTANT_RETURNS_MATCH"
    else:
        status = "FAIL"
    # Union of mismatch dates and ratio change dates: earliest actionable divergence.
    divergent = sorted(set(only_cb + only_db +
                           [iso_date(x["date"]) for x in close_mismatches] +
                           [iso_date(x["date"]) for x in ratio_changes]))
    return {
        "symbol": symbol, "status": status,
        "status_explanation": ("PASS exact dates/Close/features" if status == "EXACT" else
                               "REVIEW (đơn vị/hệ số giá khác nhưng log-return khớp)" if status == "SCALED_CONSTANT_RETURNS_MATCH" else
                               "FAIL: dates, Close, or features not consistent"),
        "db_count_in_overlap": len(ddays), "colab_count_in_overlap": len(cdays),
        "common_dates_count": len(common), "db_rows_after_end": sum(d > end for d in db_all),
        "dates_only_colab": [d.isoformat() for d in only_cb],
        "dates_only_db": [d.isoformat() for d in only_db],
        "close_match_count": close_match, "close_mismatch_count": len(close_mismatches),
        "close_max_abs_diff": str(max_close) if max_close is not None else None,
        "close_mismatches": close_mismatches,
        "ratio_min": ratio_min, "ratio_max": ratio_max,
        "constant_scale": constant_scale, "ratio_change_threshold": 1e-6,
        "ratio_change_points": ratio_changes,
        "logreturn_pairs_compared": ret_count, "logreturn": ret,
        "feature_asof_count": feature_count, "feature_asof_dates": feature_dates,
        "feature_diffs": measures, "feature_match": feature_match,
        "earliest_divergence_date": divergent[0].isoformat() if divergent else None,
    }


def audit_overlap(db_data, colab_data, artifact, *, start=None, end=DEFAULT_END,
                  close_atol=Decimal("1e-8"), feature_atol=Decimal("1e-8")):
    all_db_starts = [min(db_data[s]) for s in SYMBOLS if db_data[s]]
    all_cb_starts = [min(colab_data[s]) for s in SYMBOLS if colab_data[s]]
    if len(all_db_starts) != len(SYMBOLS) or len(all_cb_starts) != len(SYMBOLS):
        raise ValueError("Missing symbol data in one of the sources")
    # Start is earliest date shared by ALL five symbols (not simply max of min dates).
    if start is None:
        shared = set.intersection(*(set(db_data[s]) & set(colab_data[s]) for s in SYMBOLS))
        start = min(shared) if shared else None
        if start is None:
            raise ValueError("No date shared across all five symbols; cannot infer --start")
    start, end = iso_date(start), iso_date(end)
    if end < start:
        raise ValueError("--end earlier than overlap --start")
    detail = {s: audit_symbol(s, db_data[s], colab_data[s], artifact, start, end,
                              close_atol, feature_atol) for s in SYMBOLS}
    statuses = [x["status"] for x in detail.values()]
    gate = ("PASS" if all(x == "EXACT" for x in statuses) else
            "REVIEW" if all(x in ("EXACT", "SCALED_CONSTANT_RETURNS_MATCH") for x in statuses) else "FAIL")
    return {"audit_version": AUDIT_VERSION, "start": start.isoformat(), "end": end.isoformat(),
            "close_atol": str(close_atol), "feature_atol": str(feature_atol),
            "G3_DATA_GATE": gate, "symbols": detail,
            "scope_note": "PASS chỉ chứng minh nhất quán TRONG đoạn trùng; không xác minh 2019–2025, cũng không chứng minh chính sách điều chỉnh của nguồn.",
            "exchange_calendar_status": "NOT_VERIFIED (ngày chỉ có một bên chưa được đối chiếu lịch nghỉ sàn)"}


def render_markdown(report):
    output = ["# G2b — Đối chiếu đoạn trùng Colab ↔ PostgreSQL (CHỈ ĐỌC)", "",
              f"- Audit: `{report['audit_version']}`; thời gian: `{report['generated_at_vietnam']}`",
              f"- Phạm vi: `{report['start']}` → `{report['end']}`; `G3_DATA_GATE = {report['G3_DATA_GATE']}`",
              f"- Colab CSV SHA-256: `{report['colab_csv_sha256']}`",
              f"- Artifact SHA-256: `{report['artifact_sha256']}`",
              f"- Script SHA-256: `{report['script_sha256']}`", "",
              "| Mã | DB/Colab (dòng) | DB sau --end | Chỉ Colab / Chỉ DB | Close khớp/lệch | Max | Logret max | RV5 / RV20 / RV60 max | Pred / Vol max | As-of | Tỷ lệ min–max | Status |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    def display_metric(d):
        return '—' if d["max_abs_diff"] is None else f"{d['max_abs_diff']:.4g} ({d['date']})"
    for s, item in report["symbols"].items():
        m = item["feature_diffs"]
        rat = ('—' if item['ratio_min'] is None else f"{item['ratio_min']:.9g}–{item['ratio_max']:.9g}")
        output.append(f"| {s} | {item['db_count_in_overlap']}/{item['colab_count_in_overlap']} | {item['db_rows_after_end']} | "
                      f"{len(item['dates_only_colab'])}/{len(item['dates_only_db'])} | "
                      f"{item['close_match_count']}/{item['close_mismatch_count']} | {item['close_max_abs_diff'] or '—'} | "
                      f"{display_metric(item['logreturn'])} | {' / '.join(display_metric(m[k]) for k in ('rv5','rv20','rv60'))} | "
                      f"{display_metric(m['pred_log'])} / {display_metric(m['vol_daily'])} | "
                      f"{item['feature_asof_count']} | {rat} | {item['status']} |")
    output.extend(["", "## Chi tiết các mã cần xem xét (tối đa 3 ví dụ/mã)", ""])
    for s, item in report["symbols"].items():
        if item["status"] == "EXACT":
            continue
        output.extend([f"### {s}: {item['status']}",
                       f"- `{item['status_explanation']}`; constant_scale=`{item['constant_scale']}`; điểm đổi tỷ lệ={len(item['ratio_change_points'])}; ngày phân kỳ đầu={item['earliest_divergence_date'] or '—'}.",
                       f"- Ngày chỉ Colab={len(item['dates_only_colab'])}; ngày chỉ DB={len(item['dates_only_db'])}; số phiên tính được feature={item['feature_asof_count']}."])
        # One combined list of at most three actionable examples per symbol.
        examples = {}
        for d in item["dates_only_colab"]:
            examples.setdefault(d, "DB thiếu ngày có tại Colab")
        for d in item["dates_only_db"]:
            examples.setdefault(d, "DB có ngày không có tại Colab")
        for rec in item["close_mismatches"]:
            examples.setdefault(rec["date"], f"Close DB={rec['db_close']}; Colab={rec['colab_close']}; lệch={rec['abs_diff']}")
        for rec in item["ratio_change_points"]:
            examples.setdefault(rec["date"], f"TỶ LỆ ĐỔI {rec['previous_ratio']:.9g} → {rec['ratio']:.9g}")
        for d in sorted(examples)[:3]:
            output.append(f"- `{d}`: {examples[d]}")
        output.append("- Xem JSON để biết toàn bộ ngày chênh lệch, điểm đổi tỷ lệ và ngày có sai lệch feature lớn nhất.")
        output.append("")
    output.extend(["## Giới hạn", "", f"- {report['scope_note']}",
                   f"- {report['exchange_calendar_status']}",
                   "- Không sửa, scale, điều chỉnh giá; không train hoặc ghi DB. So sánh Close theo đơn vị gốc.",
                   "- SCALED_CONSTANT_RETURNS_MATCH là REVIEW, không phải PASS tuyệt đối.",
                   "- G2/G3 chưa được triển khai; duyệt riêng trước bước tiếp theo.", ""])
    return "\n".join(output)


def write_local_reports(output_dir, report):
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=7))).strftime("%Y%m%d_%H%M%S")
    jp = output_dir / f"G2b_E10_Overlap_Audit_{stamp}.json"
    mp = output_dir / f"G2b_E10_Overlap_Audit_{stamp}.md"
    if jp.exists() or mp.exists():
        raise FileExistsError("Report exists; use a different --output-dir")
    # Output files are local only. Exclusive creation; never overwrite.
    with jp.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    with mp.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(render_markdown(report))
    return jp, mp


def main(argv=None):
    p = argparse.ArgumentParser(description="G2b E10 overlap: Colab Close vs PostgreSQL; SELECT-only")
    p.add_argument("--colab-csv", type=Path, required=True)
    p.add_argument("--artifact", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--start", type=iso_date, default=None, help="Default earliest date common to both for all five symbols")
    p.add_argument("--end", type=iso_date, default=DEFAULT_END)
    p.add_argument("--close-atol", type=str, default="1e-8")
    p.add_argument("--feature-atol", type=str, default="1e-8")
    opts = p.parse_args(argv)
    close_tol = validate_tolerance(opts.close_atol, "close")
    feature_tol = validate_tolerance(opts.feature_atol, "feature")
    csv_digest = verify_sidecar(opts.colab_csv)
    artifact, artifact_digest = parse_artifact(opts.artifact, Path(str(opts.artifact) + ".sha256"))
    colab_data = read_colab_csv(opts.colab_csv)
    print("Colab CSV and pinned E10 artifact SHA-256 verified. Starting SELECT-only database audit.")
    from .config import connection  # no credentials printed, no DB writes
    db_rows, known = fetch_db_records(connection)
    if {s for (s,) in known} != set(SYMBOLS):
        raise ValueError("PostgreSQL missing one or more supported stock symbols")
    db_data = index_db_records(db_rows)
    result = audit_overlap(db_data, colab_data, artifact,
                           start=opts.start, end=opts.end, close_atol=close_tol, feature_atol=feature_tol)
    result.update({"colab_csv_sha256": csv_digest, "artifact_sha256": artifact_digest,
                   "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   "generated_at_vietnam": datetime.now(timezone(timedelta(hours=7))).isoformat()})
    jpath, mpath = write_local_reports(opts.output_dir, result)
    print("G2b READ-ONLY audit complete; G3_DATA_GATE:", result["G3_DATA_GATE"])
    print("Markdown:", mpath)
    print("JSON:", jpath)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        if isinstance(exc, (ValueError, FileNotFoundError, ImportError)):
            detail = f": {exc}"
        else:
            detail = safe_database_error(exc)
        print(f"G2b STOP: {type(exc).__name__}{detail}. Không có thay đổi DB.", file=sys.stderr)
        sys.exit(2)
