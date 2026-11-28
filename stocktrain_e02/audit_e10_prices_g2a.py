"""G2a E10: PostgreSQL PRICE-ONLY, READ-ONLY audit (no model inference).

Place this file inside stocktrain_e02 and run from its parent directory:
    python -m stocktrain_e02.audit_e10_prices_g2a --artifact PATH_TO_JSON --output-dir PATH

Uses existing stocktrain_e02.config.connection() to load DB credentials from the
existing environment. PostgreSQL connection is REPEATABLE READ + READ ONLY;
all SQL statements are SELECT. Output is limited to local JSON/Markdown reports.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SYMBOLS = ("FPT", "HPG", "VCB", "VNM", "SSI")
PINNED_ARTIFACT_SHA256 = "dacd7e4dc0bbb0d67100060492c0386f3c2e05fa7ab9ad1bdc1d78f4666918ac"
EXPECTED_EXPERIMENT_ID = "E10_H5_VOL_HAR_S0_SEED42"
EXPECTED_CRITERIA_HASH = "7017bdeddda62e4e50cfc6d8731975a66ac9e5a64a49fef94ea1d32eb95c3c5b"
EXAMPLES = (("2026-04-29", "2026-05-04"), ("2026-08-28", "2026-09-03"))


def as_date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid ISO date {s!r}") from exc


def count_weekdays_strictly_between(a: date, b: date) -> int:
    """Weekdays between observed dates, excluding endpoints; NOT an exchange calendar."""
    d = a + timedelta(days=1)
    n = 0
    while d < b:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def business_age(last: date, today: date) -> int:
    """Mirrors np.busday_count(last, today) for ordinary Mon-Fri (holiday-unaware)."""
    d, n = last, 0
    while d < today:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def format_decimal(value):
    return None if value is None else str(value)


def parse_artifact(artifact_path: Path, sha_path: Path):
    raw = artifact_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != PINNED_ARTIFACT_SHA256:
        raise ValueError(f"Artifact SHA-256 mismatch: got {digest}; expected PINNED digest")
    # Require an independent sidecar for the audit; verify filename if included.
    tokens = sha_path.read_text(encoding="utf-8-sig").strip().split()
    if not tokens or tokens[0].lower() != digest:
        raise ValueError("Sidecar .sha256 missing or does not match pinned JSON")
    if len(tokens) >= 2 and tokens[1].lstrip("* ") != artifact_path.name:
        raise ValueError("Sidecar filename does not match artifact filename")
    data = json.loads(raw.decode("utf-8-sig"))
    if data.get("experiment_id") != EXPECTED_EXPERIMENT_ID:
        raise ValueError("Incorrect artifact experiment_id")
    if data.get("criteria_hash") != EXPECTED_CRITERIA_HASH:
        raise ValueError("Incorrect artifact criteria_hash")
    if (data.get("model"), data.get("horizon"), data.get("features")) != (
        "HAR_OLS", 5, ["rv5", "rv20", "rv60"]
    ):
        raise ValueError("Incorrect model/horizon/feature ordering")
    if data.get("research_status") != "dev_pass_unconfirmed" or data.get("scope") != "dev_folds_1_3":
        raise ValueError("Artifact research status/scope mismatch")
    pv = data.get("parity_vectors")
    if not isinstance(pv, dict) or set(pv) != set(SYMBOLS):
        raise ValueError("Expected parity vectors for exactly five stocks")
    for sym in SYMBOLS:
        if len(pv[sym]) != 2:
            raise ValueError(f"{sym}: expected 2 parity windows")
        for vec in pv[sym]:
            dates = vec.get("close_dates", [])
            closes = vec.get("close", [])
            if len(dates) != 61 or len(closes) != 61:
                raise ValueError(f"{sym}: parity vector must have 61 closes and 61 dates")
            ds = [as_date(v) for v in dates]
            if len(set(ds)) != 61 or ds != sorted(ds) or ds[-1].isoformat() != vec.get("as_of"):
                raise ValueError(f"{sym}: invalid ordered close_dates/as_of")
            if vec.get("fold_source") != 3 or vec.get("segment") != "test":
                raise ValueError(f"{sym}: expected test vector from Fold 3 only")
            if any(not math.isfinite(float(x)) or float(x) <= 0 for x in closes):
                raise ValueError(f"{sym}: invalid parity Close")
    return data, digest


def compute_rv_features(close):
    """Pure-Python RV at final as_of; 61 positive finite Close values required."""
    if len(close) < 61 or any(not numeric_close_valid(x) for x in close):
        raise ValueError("RV requires >=61 finite positive closes")
    prices = [float(x) for x in close[-61:]]
    log_prices = [math.log(x) for x in prices]
    returns = [b - a for a, b in zip(log_prices, log_prices[1:])]
    features = {}
    for k in (5, 20, 60):
        squared_mean = sum(r * r for r in returns[-k:]) / k
        features[f"rv{k}"] = math.log(math.sqrt(squared_mean) + 1e-4)
    return returns, features


def numeric_close_valid(x) -> bool:
    try:
        y = Decimal(str(x))
        return y.is_finite() and y > 0
    except (InvalidOperation, ValueError):
        return False


def date_gap_details(all_dates, threshold):
    gaps = []
    for before, after in zip(all_dates, all_dates[1:]):
        missing_weekdays = count_weekdays_strictly_between(before, after)
        if missing_weekdays >= threshold:
            gaps.append({"from": before.isoformat(), "to": after.isoformat(),
                         "calendar_days": (after - before).days,
                         "weekdays_between": missing_weekdays})
    return gaps


def audit_records(records, artifact, *, audit_start, audit_end, expected_sessions,
                  tolerance, weekday_gap_min, today, stale_max):
    """Pure computation layer: accepts records as (symbol, date, close, source)."""
    by_symbol = {s: {} for s in SYMBOLS}
    duplicates = []
    for symbol, d, close, source in records:
        if symbol not in by_symbol:
            continue
        day = d if isinstance(d, date) else as_date(str(d))
        if day in by_symbol[symbol]:
            duplicates.append({"symbol": symbol, "date": day.isoformat()})
        else:
            by_symbol[symbol][day] = (close, source)

    in_range = {s: {d for d in by_symbol[s] if audit_start <= d <= audit_end} for s in SYMBOLS}
    union_dates = set().union(*in_range.values())
    common_dates = set.intersection(*(in_range[s] for s in SYMBOLS))
    symbols_detail = {}
    for sym in SYMBOLS:
        all_rows = by_symbol[sym]
        days = sorted(in_range[sym])
        all_sorted = sorted(all_rows)
        invalid_rows = [{"date": d.isoformat(), "value": format_decimal(all_rows[d][0])}
                        for d in all_sorted if not numeric_close_valid(all_rows[d][0])]
        per_gap = date_gap_details(days, weekday_gap_min)
        latest = all_sorted[-1] if all_sorted else None
        age = business_age(latest, today) if latest and latest <= today else None
        sources = Counter(str(src) if src is not None else "NULL" for _, src in all_rows.values())
        symbols_detail[sym] = {
            "total_rows_since_audit_start": len(all_rows),
            "count_in_audit_range": len(days),
            "expected_sessions": expected_sessions,
            "count_matches_1745_target": len(days) == expected_sessions,
            "first_in_range": days[0].isoformat() if days else None,
            "last_in_range": days[-1].isoformat() if days else None,
            "first_row_from_db": all_sorted[0].isoformat() if all_sorted else None,
            "latest_row_from_db": latest.isoformat() if latest else None,
            "future_date_rows": [d.isoformat() for d in all_sorted if d > today],
            "age_weekdays_from_latest": age,
            "stale_heuristic": None if age is None else age > stale_max,
            "close_invalid_count": len(invalid_rows),
            "close_invalid_rows": invalid_rows,
            "unique_source_values": dict(sources),
            "range_gaps_weekday_threshold": per_gap,
            "dates_present_in_other_stocks_but_missing": [d.isoformat() for d in sorted(union_dates - in_range[sym])],
        }

    common_gap_records = []
    for gap in date_gap_details(sorted(common_dates), weekday_gap_min):
        # Union can contain valid trading days absent in ONE ticker; display these separately.
        a = as_date(gap["from"])
        b = as_date(gap["to"])
        intervening = sorted(d for d in union_dates if a < d < b)
        gap["intervening_days_in_any_stock"] = [d.isoformat() for d in intervening]
        gap["possible_market_closure"] = len(intervening) == 0
        common_gap_records.append(gap)

    # Explicitly evaluate the ten gaps the user provided: 2 intervals for each of five symbols.
    reviewed_examples = []
    for sym in SYMBOLS:
        for first, second in EXAMPLES:
            a, b = as_date(first), as_date(second)
            dates_present_between = sorted(d for d in in_range[sym] if a < d < b)
            reviewed_examples.append({"symbol": sym, "from": first, "to": second,
                "calendar_days": (b - a).days,
                "weekdays_between": count_weekdays_strictly_between(a, b),
                "first_date_in_db": a in in_range[sym],
                "last_date_in_db": b in in_range[sym],
                "intervening_dates_in_db": [d.isoformat() for d in dates_present_between],
                "consecutive_observed_sessions": (a in in_range[sym] and b in in_range[sym]
                                                  and len(dates_present_between) == 0),
                "holiday_validation": "NOT_VERIFIED_EXCHANGE_CALENDAR"})

    parity_detail = []
    summary = {"expected_vectors": 10, "expected_close_points": 610, "present_date_points": 0,
               "close_match_points": 0, "missing_date_points": 0,
               "mismatched_close_points": 0, "extra_dates_across_windows": 0}
    tol_decimal = Decimal(str(tolerance))
    feature_tol = 1e-8  # Fixed E10 feature/prediction parity tolerance; close tolerance unchanged.
    for sym in SYMBOLS:
        db_prices = by_symbol[sym]
        for v in artifact["parity_vectors"][sym]:
            expected_dates = [as_date(t) for t in v["close_dates"]]
            expect_set = set(expected_dates)
            extras = [d.isoformat() for d in sorted(db_prices) if expected_dates[0] <= d <= expected_dates[-1] and d not in expect_set]
            missing = []
            mismatched = []
            matched = 0
            largest_diff = Decimal("0")
            for d, expected in zip(expected_dates, v["close"]):
                if d not in db_prices:
                    missing.append(d.isoformat())
                    continue
                summary["present_date_points"] += 1
                actual = db_prices[d][0]
                if not numeric_close_valid(actual):
                    mismatched.append({"date": d.isoformat(), "db_close": format_decimal(actual),
                                       "artifact_close": expected, "problem": "invalid_DB_Close"})
                    continue
                actual_dec = Decimal(str(actual))
                expected_dec = Decimal(str(expected))
                diff = abs(actual_dec - expected_dec)
                largest_diff = max(largest_diff, diff)
                if diff <= tol_decimal:
                    matched += 1
                    summary["close_match_points"] += 1
                else:
                    mismatched.append({"date": d.isoformat(), "db_close": str(actual_dec),
                                       "artifact_close": expected, "abs_diff": str(diff)})
            summary["missing_date_points"] += len(missing)
            summary["mismatched_close_points"] += len(mismatched)
            summary["extra_dates_across_windows"] += len(extras)
            close_exact = len(missing) == 0 and len(extras) == 0 and matched == 61
            ratio_min = ratio_max = constant_scale = None
            max_abs_logret_diff = rv_max_abs_diff = pred_abs_diff = vol_abs_diff = None
            feature_match = False
            if not missing and not extras and all(numeric_close_valid(db_prices[d][0]) for d in expected_dates):
                actual_prices = [float(db_prices[d][0]) for d in expected_dates]
                reference_prices = [float(x) for x in v["close"]]
                ratios = [db / ref for db, ref in zip(actual_prices, reference_prices)]
                ratio_min, ratio_max = min(ratios), max(ratios)
                constant_scale = ratio_max - ratio_min <= 1e-9 * ratio_max
                actual_returns, features = compute_rv_features(actual_prices)
                reference_returns, _ = compute_rv_features(reference_prices)
                max_abs_logret_diff = max(abs(a - b) for a, b in zip(actual_returns, reference_returns))
                rv_max_abs_diff = max(abs(features[name] - float(v[name])) for name in ("rv5", "rv20", "rv60"))
                params = artifact["per_symbol"][sym]
                pred_log = float(params["intercept"]) + sum(
                    float(coef) * features[name]
                    for coef, name in zip(params["coef"], ("rv5", "rv20", "rv60"))
                )
                vol_daily = math.exp(pred_log) - 1e-4
                pred_abs_diff = abs(pred_log - float(v["pred_log"]))
                vol_abs_diff = abs(vol_daily - float(v["vol_daily"]))
                feature_match = (rv_max_abs_diff <= feature_tol and
                                 pred_abs_diff <= feature_tol and vol_abs_diff <= feature_tol)
            if close_exact:
                status = "PRICE_EXACT"
            elif constant_scale is True and feature_match:
                status = "SCALED_CONSTANT_RETURNS_MATCH"
            else:
                status = "FAIL"
            # Three factual (date, DB Close, artifact Close) rows for the first affected window.
            sample_rows = []
            for item in mismatched:
                sample_rows.append((item["date"], item["db_close"], item["artifact_close"]))
            for day in missing:
                sample_rows.append((day, "MISSING", dict(zip(v["close_dates"], v["close"]))[day]))
            for day in extras:
                sample_rows.append((day, str(db_prices[as_date(day)][0]), "— (ngày lạ)"))
            if len(sample_rows) < 3:
                seen = {item[0] for item in sample_rows}
                for day, reference in zip(v["close_dates"], v["close"]):
                    if day not in seen:
                        actual = db_prices.get(as_date(day))
                        sample_rows.append((day, str(actual[0]) if actual else "MISSING", reference))
                        if len(sample_rows) == 3:
                            break
            parity_detail.append({"symbol": sym, "as_of": v["as_of"],
                                  "first_close_date": expected_dates[0].isoformat(),
                                  "expected_close_count": 61, "date_present_count": 61 - len(missing),
                                  "close_match_count": matched,
                                  "max_abs_close_difference": str(largest_diff),
                                  "missing_dates": missing, "unexpected_db_dates": extras,
                                  "close_mismatches": mismatched,
                                  "ratio_min": ratio_min, "ratio_max": ratio_max,
                                  "constant_scale": constant_scale,
                                  "max_abs_logret_diff": max_abs_logret_diff,
                                  "rv_max_abs_diff": rv_max_abs_diff,
                                  "pred_abs_diff": pred_abs_diff, "vol_abs_diff": vol_abs_diff,
                                  "status": status, "feature_match": feature_match,
                                  "sample_rows": sample_rows[:3],
                                  "pass": close_exact})

    count_ok = all(symbols_detail[s]["count_matches_1745_target"] for s in SYMBOLS)
    valid_closes = all(symbols_detail[s]["close_invalid_count"] == 0 for s in SYMBOLS)
    in_scope = all(symbols_detail[s]["dates_present_in_other_stocks_but_missing"] == [] for s in SYMBOLS)
    parity_ok = all(item["pass"] for item in parity_detail)
    no_dups = not duplicates
    report = {
        "audit_version": "G2a_prices_read_only_v2",
        "generated_at_vietnam": datetime.now(timezone(timedelta(hours=7))).isoformat(),
        "audit_window": {"start": audit_start.isoformat(), "end": audit_end.isoformat(),
                         "expected_sessions_each_symbol": expected_sessions},
        "parameters": {"close_atol": str(tolerance), "close_rtol": "0", "weekday_gap_min": weekday_gap_min,
                       "stale_max_business_days": stale_max, "calendar": "Mon-Fri heuristic only; no VN exchange holidays"},
        "symbols": symbols_detail,
        "parity": {"summary": summary, "vectors": parity_detail},
        "cross_symbol": {"union_session_count": len(union_dates),
                         "intersection_session_count": len(common_dates),
                         "shared_gaps_from_intersection": common_gap_records},
        "user_reported_gaps": reviewed_examples,
        "duplicate_dates": duplicates,
        "checks": {"1745_rows_per_symbol": count_ok, "finite_positive_close": valid_closes,
                   "no_symbol_specific_missing_union_dates": in_scope,
                   "parity_close_exact_10_windows": parity_ok,
                   "parity_features_10_windows": all(item["feature_match"] for item in parity_detail),
                   "no_duplicate_dates": no_dups},
        "notes": [
            "A shared gap on all five symbols is NOT proof of missing data: consult actual exchange holiday calendar.",
            "1745 is a user-specified benchmark, not an exchange-calendar-derived expected count.",
            "The DB and artifact values are compared without silently scaling/adjusting Close.",
            "The script never fits a model, does not modify PostgreSQL, and does not run E02/E10 pipeline.",
        ]
    }
    return report


def md_table(rows):
    out = []
    for row in rows:
        out.append("| " + " | ".join(str(v).replace("|", "/").replace("\n", " ") for v in row) + " |")
    return "\n".join(out)


def render_report(report, digest):
    window = report["audit_window"]
    parm = report["parameters"]
    output = [
        "# G2a – Kiểm toán Close PostgreSQL (chỉ đọc)", "",
        f"Thời gian: `{report['generated_at_vietnam']}`; artifact SHA-256: `{digest}`.",
        f"Audit script SHA-256: `{report['script_sha256']}`.",
        f"Phạm vi: `{window['start']}` đến `{window['end']}`; mốc đối chiếu: **{window['expected_sessions_each_symbol']} phiên/mã**.",
        "Các truy vấn PostgreSQL đều là SELECT trong transaction READ ONLY/REPEATABLE READ. Không viết DB.", "",
        "## 1. Tổng quan 5 mã", "",
        "| Mã | Phiên trong khoảng | =1745? | Ngày đầu | Ngày cuối trong khoảng | DB mới nhất | Close lỗi | Mất ngày so mã khác | Stale heuristic |",
        "|---|---:|:---:|---|---|---|---:|---:|:---:|"
    ]
    for sym, r in report["symbols"].items():
        output.append(f"| {sym} | {r['count_in_audit_range']} | {'Đạt' if r['count_matches_1745_target'] else 'KHÁC'} | {r['first_in_range'] or '—'} | {r['last_in_range'] or '—'} | {r['latest_row_from_db'] or '—'} | {r['close_invalid_count']} | {len(r['dates_present_in_other_stocks_but_missing'])} | {'Có' if r['stale_heuristic'] else 'Không/không rõ'} |")
    output.extend(["", "### Nguồn giá được ghi trong DB (không chứng minh raw/adjusted)", ""])
    for sym, r in report["symbols"].items():
        output.append(f"- `{sym}`: `{json.dumps(r['unique_source_values'], ensure_ascii=False)}`; age weekdays: `{r['age_weekdays_from_latest']}`; ngày tương lai: `{len(r['future_date_rows'])}`")
    output.extend(["", "## 2. Đối chiếu 10 parity vectors (61 Close/vector)", "",
                   f"So trực tiếp DB và artifact, `atol={parm['close_atol']}`, `rtol=0`, không tự scale/adjust.", "",
                   "| Mã | as_of | Đủ ngày | Close khớp | Ngày DB bất ngờ | Max abs diff | Kết luận | Trạng thái | Tỷ lệ DB/artifact (min–max) | rv sai lệch tối đa | pred/vol sai lệch tối đa |",
                   "|---|---|---:|---:|---:|---:|---|---|---|---:|---|"])
    for v in report['parity']['vectors']:
        ratios = "—" if v['ratio_min'] is None else f"{v['ratio_min']:.12g}–{v['ratio_max']:.12g}"
        rv = "—" if v['rv_max_abs_diff'] is None else f"{v['rv_max_abs_diff']:.3g}"
        pred_vol = "—" if v['pred_abs_diff'] is None else f"{v['pred_abs_diff']:.3g}/{v['vol_abs_diff']:.3g}"
        status_label = ("REVIEW (đơn vị/hệ số giá khác nhưng log-return khớp)"
                        if v['status'] == "SCALED_CONSTANT_RETURNS_MATCH" else v['status'])
        output.append(f"| {v['symbol']} | {v['as_of']} | {v['date_present_count']}/61 | {v['close_match_count']}/61 | {len(v['unexpected_db_dates'])} | {v['max_abs_close_difference']} | {'PASS' if v['pass'] else 'FAIL'} | {status_label} | {ratios} | {rv} | {pred_vol} |")
    summ = report['parity']['summary']
    output.extend(["", f"Tổng: **{summ['close_match_points']}/610** Close khớp; thiếu ngày `{summ['missing_date_points']}`, sai giá `{summ['mismatched_close_points']}`, ngày DB phát sinh trong cửa sổ `{summ['extra_dates_across_windows']}`."])
    affected = next((v for v in report['parity']['vectors'] if v['status'] != "PRICE_EXACT"), None)
    if affected:
        output.append(f"Ví dụ đúng **3 dòng** từ cửa sổ đầu tiên cần xem `{affected['symbol']}` / `{affected['as_of']}`; xem JSON để biết đầy đủ ngày thiếu/ngày lạ:")
        for day, db_close, artifact_close in affected["sample_rows"]:
            output.append(f"- Ngày `{day}`; db_close=`{db_close}`; artifact_close=`{artifact_close}`")
    output.extend(["", "## 3. Khoảng trống ngày giao dịch", "",
                   "Khoảng trống chung trên cả 5 mã **không tự động là lỗi**: cần xác nhận lịch nghỉ sàn. Ngày làm việc Mon–Fri là heuristic, không phải lịch HOSE/HNX.", "",
                   "### Hai khoảng bạn đã báo", "",
                   "| Mã | Từ → đến | Chênh ngày lịch | Thứ Hai–Sáu ở giữa | Có hai đầu mút, không có phiên giữa? |",
                   "|---|---|---:|---:|:---:|"])
    for g in report['user_reported_gaps']:
        output.append(f"| {g['symbol']} | {g['from']} → {g['to']} | {g['calendar_days']} | {g['weekdays_between']} | {'Đúng' if g['consecutive_observed_sessions'] else 'Không đủ chứng cứ'} |")
    output.extend(["", "### Các khoảng trống chung cần đối chiếu lịch nghỉ sàn", ""])
    gaps = report['cross_symbol']['shared_gaps_from_intersection']
    for g in gaps[:50]:
        output.append(f"- `{g['from']}` → `{g['to']}`: {g['calendar_days']} ngày lịch; {g['weekdays_between']} ngày Mon–Fri ở giữa; không có mã nào có phiên xen giữa: {g['possible_market_closure']}")
    if len(gaps) > 50:
        output.append(f"- Còn {len(gaps)-50} khoảng, xem JSON đầy đủ.")
    output.extend(["", "### Ngày có ở mã khác nhưng bị thiếu theo từng mã", ""])
    for sym, item in report['symbols'].items():
        missing = item['dates_present_in_other_stocks_but_missing']
        output.append(f"- `{sym}`: {len(missing)} ngày. Ví dụ: `{', '.join(missing[:30]) or 'không có'}`")
    output.extend(["", "## 4. Các phép kiểm tra tổng hợp", ""])
    for name, passed in report['checks'].items():
        output.append(f"- `{'PASS' if passed else 'REVIEW/FAIL'}` – `{name}`")
    output.extend(["", "## 5. Giới hạn và kết luận", "",
                   "- Không xác định giá raw/adjusted chỉ từ cột `nguon`.",
                   "- Không tự sửa dữ liệu; feature RV/prediction chỉ được tính trong bộ nhớ để kiểm toán, không huấn luyện hay ghi bảng dự báo.",
                   "- Không có lịch giao dịch sàn xác thực: các khoảng nghỉ chung cần rà soát thủ công, không kết luận thiếu phiên chỉ do 5–6 ngày lịch.",
                   "- File JSON kèm theo chứa toàn bộ ngày thiếu, giá lệch và các khoảng trống (báo cáo Markdown chỉ hiển thị ví dụ).",
                   "- G2 chỉ bắt đầu sau khi bạn xem và duyệt báo cáo G2a.", ""])
    return "\n".join(output)


def fetch_db_records(connection_factory, start_date):
    conn = connection_factory()
    try:
        # Must happen before any query; PostgreSQL rejects all writes within this session.
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with conn.cursor() as cur:
            cur.execute("""SELECT c.ky_hieu, g.ngay_giao_dich, g.gia_dong_cua, g.nguon
                           FROM public.co_phieu AS c
                           JOIN public.gia_co_phieu AS g ON g.ma_co_phieu = c.ma_co_phieu
                           WHERE c.ky_hieu = ANY(%s) AND g.ngay_giao_dich >= %s
                           ORDER BY c.ky_hieu, g.ngay_giao_dich""", (list(SYMBOLS), start_date))
            rows = cur.fetchall()
            cur.execute("""SELECT ky_hieu FROM public.co_phieu
                           WHERE ky_hieu = ANY(%s) ORDER BY ky_hieu""", (list(SYMBOLS),))
            stocks = cur.fetchall()
        return rows, stocks
    finally:
        # Even a SELECT opens a transaction; rollback ends the read-only snapshot cleanly.
        try:
            conn.rollback()
        finally:
            conn.close()


def main(argv=None):
    p = argparse.ArgumentParser(description="G2a E10 PostgreSQL Close parity audit; SELECT-only")
    p.add_argument("--artifact", type=Path, required=True, help="e10_har_artifact_v0.json path")
    p.add_argument("--sha-file", type=Path, help="Sidecar .sha256 path; default artifact.json.sha256")
    p.add_argument("--output-dir", type=Path, required=True, help="Local reports folder OUTSIDE project")
    p.add_argument("--start", type=as_date, default=as_date("2019-09-16"))
    p.add_argument("--end", type=as_date, default=as_date("2026-09-11"))
    p.add_argument("--expected-sessions", type=int, default=1745)
    p.add_argument("--close-atol", type=str, default="1e-8")
    p.add_argument("--gap-weekdays-min", type=int, default=2)
    p.add_argument("--stale-max-weekdays", type=int, default=5)
    opts = p.parse_args(argv)
    if opts.end < opts.start or opts.expected_sessions <= 0 or opts.gap_weekdays_min < 1:
        p.error("Invalid audit range or counts")
    try:
        tol = Decimal(opts.close_atol)
    except InvalidOperation:
        p.error("Invalid --close-atol")
    if not tol.is_finite() or tol < 0:
        p.error("--close-atol must be a finite nonnegative number")

    sha_path = opts.sha_file or Path(str(opts.artifact) + ".sha256")
    artifact, artifact_digest = parse_artifact(opts.artifact, sha_path)
    print("Artifact verified with pinned SHA-256 and sidecar; SELECT-only DB audit starting.")
    from .config import connection  # existing settings, no secret printing
    records, stocks = fetch_db_records(connection, opts.start)
    known = {symbol for (symbol,) in stocks}
    if known != set(SYMBOLS):
        raise RuntimeError(f"DB missing symbols: {sorted(set(SYMBOLS)-known)}")
    today = datetime.now(timezone(timedelta(hours=7))).date()
    result = audit_records(records, artifact, audit_start=opts.start, audit_end=opts.end,
                           expected_sessions=opts.expected_sessions, tolerance=tol,
                           weekday_gap_min=opts.gap_weekdays_min, today=today,
                           stale_max=opts.stale_max_weekdays)
    result["artifact_sha256"] = artifact_digest
    result["script_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    result["db_stock_activity"] = None  # Activity field intentionally not queried.
    result["query_record_count"] = len(records)
    # Local filesystem report only; NO DB writes, no models, no migration.
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone(timedelta(hours=7))).strftime("%Y%m%d_%H%M%S")
    target_json = opts.output_dir / f"G2a_E10_Price_Audit_{timestamp}.json"
    target_md = opts.output_dir / f"G2a_E10_Price_Audit_{timestamp}.md"
    if target_json.exists() or target_md.exists():
        raise FileExistsError("Report path exists; retry with different timestamp or output directory")
    with target_json.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with target_md.open("x", encoding="utf-8") as f:
        f.write(render_report(result, artifact_digest))
    print("READ-ONLY DB audit complete. Local report:", target_md)
    print("Machine-readable details:", target_json)
    print("Summary:", {k: "PASS" if v else "REVIEW" for k, v in result["checks"].items()})
    return 0  # report findings are informational; review before moving to G2


def safe_database_error(exc):
    """Structured diagnostics only: never use str(exc), redact identifying details."""
    pgcode = getattr(exc, "pgcode", None)
    primary = getattr(getattr(exc, "diag", None), "message_primary", None)
    if pgcode is None and primary is None:
        return ": kiểm tra kết nối PostgreSQL/quyền SELECT; không in DSN hay mật khẩu"
    # PostgreSQL's primary message can include usernames or hostnames.
    primary = str(primary) if primary is not None else None
    if primary is not None:
        primary = re.sub(r'(?i)\b(for user|role|user|username)\s+["\']?[^"\'\s,;]+["\']?',
                         r'\1 [REDACTED]', primary)
        primary = re.sub(r'(?i)\b(host|hostname|server|password|pwd|user|username|dsn)\s*[=:]\s*[^,;\s]+',
                         r'\1=[REDACTED]', primary)
        primary = re.sub(r'(?i)\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b', '[REDACTED_IP]', primary)
        primary = re.sub(r'(?i)\b(?:localhost|[a-z0-9-]+\.[a-z0-9.-]+)\b', '[REDACTED_HOST]', primary)
        # Output a single line even for unexpected multi-line diagnostic text.
        primary = primary.splitlines()[0][:240]
    return f": pgcode={pgcode!r}; message_primary={primary!r}"


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # No raw database-driver exception text: it could contain credentials or DSN.
        # Safe validation errors are helpful for diagnosing artifact/file issues.
        if isinstance(exc, (ValueError, FileNotFoundError, ImportError)):
            detail = f": {exc}"
        else:
            detail = safe_database_error(exc)
        print(f"G2a STOP: {type(exc).__name__}{detail}. Không có thay đổi DB.", file=sys.stderr)
        sys.exit(2)
