"""E10 HAR_OLS independent read-only inference; no database connection is made here.

Research status remains dev_pass_unconfirmed. Do not interpret the predicted
five-session forward daily RMS as direction, probability, or annualized risk.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import numpy as np

PINNED_ARTIFACT_SHA256 = "dacd7e4dc0bbb0d67100060492c0386f3c2e05fa7ab9ad1bdc1d78f4666918ac"
EXPERIMENT_ID = "E10_H5_VOL_HAR_S0_SEED42"
CRITERIA_HASH = "7017bdeddda62e4e50cfc6d8731975a66ac9e5a64a49fef94ea1d32eb95c3c5b"
ARTIFACT_VERSION = "e10_har_artifact_v0"
RESEARCH_STATUS = "dev_pass_unconfirmed"
SCOPE = "dev_folds_1_3"
SYMBOLS = ("VNM", "VCB", "FPT", "HPG", "SSI")
FEATURES = ("rv5", "rv20", "rv60")
VOLATILITY_UNIT = "daily_log_return_rms (fraction, chưa annualize)"
DEFAULT_ARTIFACT_PATH = Path(__file__).resolve().parent / "artifacts" / "e10_v0" / "e10_har_artifact_v0.json"


class E10ArtifactError(ValueError):
    """Artifact verification failed; messages contain no filesystem or DB secrets."""


class E10PriceError(ValueError):
    """Price history is invalid or insufficient for E10."""


def artifact_path_from_environment() -> Path:
    return Path(os.environ.get("E10_ARTIFACT_PATH", str(DEFAULT_ARTIFACT_PATH)))


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise E10PriceError("Date must be YYYY-MM-DD or datetime.date")
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise E10PriceError("Invalid date; expected YYYY-MM-DD") from exc
    if day.isoformat() != value:
        raise E10PriceError("Date must use YYYY-MM-DD")
    return day


def _validate_artifact(data: Any) -> dict:
    """Semantic validation performed AFTER byte-level pinned digest verification."""
    if not isinstance(data, dict):
        raise E10ArtifactError("Artifact root must be a JSON object")
    expected = {
        "artifact_version": ARTIFACT_VERSION, "experiment_id": EXPERIMENT_ID,
        "criteria_hash": CRITERIA_HASH, "model": "HAR_OLS", "horizon": 5,
        "features": list(FEATURES), "research_status": RESEARCH_STATUS,
        "scope": SCOPE, "output_unit": VOLATILITY_UNIT,
        "inverse_transform": "exp(pred_log) - 1e-4",
    }
    for key, value in expected.items():
        if data.get(key) != value:
            raise E10ArtifactError("Artifact field mismatch: " + key)
    est = data.get("estimator")
    if not isinstance(est, dict) or est.get("fit_intercept") is not True or est.get("scaler", "missing") is not None:
        raise E10ArtifactError("Artifact estimator must have intercept and no scaler")
    per_symbol = data.get("per_symbol")
    if not isinstance(per_symbol, dict) or set(per_symbol) != set(SYMBOLS):
        raise E10ArtifactError("Artifact must contain exactly five supported symbols")
    for symbol in SYMBOLS:
        model = per_symbol[symbol]
        if not isinstance(model, dict) or model.get("features") != list(FEATURES):
            raise E10ArtifactError(symbol + ": invalid ordered feature list")
        coef = model.get("coef")
        if not isinstance(coef, list) or len(coef) != 3:
            raise E10ArtifactError(symbol + ": require 3 coefficients")
        for field, number in [("intercept", model.get("intercept")), *[(f"coef[{i}]", x) for i, x in enumerate(coef)]]:
            if isinstance(number, bool) or not isinstance(number, (float, int)) or not math.isfinite(number):
                raise E10ArtifactError(symbol + ": invalid numeric " + field)
        if model.get("fold_source") != 3:
            raise E10ArtifactError(symbol + ": wrong development fold")
        try:
            if not isinstance(model.get("trained_until_feature_date"), str):
                raise ValueError("missing trained until")
            _parse_date(model["trained_until_feature_date"])
        except (ValueError, E10PriceError) as exc:
            raise E10ArtifactError(symbol + ": invalid trained_until_feature_date") from exc
    vectors = data.get("parity_vectors")
    if not isinstance(vectors, dict) or set(vectors) != set(SYMBOLS):
        raise E10ArtifactError("Artifact parity vectors missing symbols")
    for symbol in SYMBOLS:
        if not isinstance(vectors[symbol], list) or len(vectors[symbol]) != 2:
            raise E10ArtifactError(symbol + ": expected 2 parity vectors")
        for vec in vectors[symbol]:
            if not isinstance(vec, dict) or len(vec.get("close", [])) != 61 or len(vec.get("close_dates", [])) != 61:
                raise E10ArtifactError(symbol + ": malformed 61-point parity vector")
    return data


def load_artifact(path, expected_sha256=PINNED_ARTIFACT_SHA256, sidecar_path=None) -> dict:
    """Require the pinned digest AND sidecar digest; caller cannot bypass the pin."""
    src = Path(path)
    sidecar = Path(sidecar_path) if sidecar_path is not None else Path(str(src) + ".sha256")
    try:
        raw = src.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != PINNED_ARTIFACT_SHA256 or digest != expected_sha256:
            raise E10ArtifactError("Artifact SHA-256 does not match pinned approved digest")
        tokens = sidecar.read_text(encoding="utf-8-sig").strip().split()
        if not tokens or tokens[0].lower() != digest:
            raise E10ArtifactError("Artifact sidecar SHA-256 mismatch")
        if len(tokens) >= 2 and tokens[1].lstrip("* ") != src.name:
            raise E10ArtifactError("Artifact sidecar filename mismatch")
        data = json.loads(raw.decode("utf-8-sig"))
    except FileNotFoundError as exc:
        raise E10ArtifactError("Artifact or SHA-256 sidecar is missing") from exc
    except OSError as exc:
        raise E10ArtifactError("Unable to read artifact or sidecar") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise E10ArtifactError("Artifact JSON is invalid") from exc
    _validate_artifact(data)
    data = dict(data)
    data["_verified_sha256"] = digest
    return data


def _prices_array(close, *, min_count: int = 61) -> np.ndarray:
    try:
        arr = np.asarray(close, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as exc:
        raise E10PriceError("Close values must be numeric") from exc
    if arr.ndim != 1 or arr.size < min_count:
        raise E10PriceError("Close must be a 1D sequence of at least 61 sessions")
    if not bool(np.all(np.isfinite(arr))) or not bool(np.all(arr > 0.0)):
        raise E10PriceError("Close values must be finite and greater than zero")
    return arr


def compute_rv_features(close) -> dict:
    """Calculate trailing RV features in float64, using exactly last 61 Close."""
    values = _prices_array(close)[-61:]
    returns = np.diff(np.log(values))
    return {f"rv{k}": float(np.log(np.sqrt(np.mean(np.square(returns[-k:]), dtype=np.float64)) + 1e-4))
            for k in (5, 20, 60)}


def _business_age(last: date, today: date) -> int:
    n, day = 0, last
    while day < today:
        if day.weekday() < 5:
            n += 1
        day += timedelta(days=1)
    return n


def validate_price_series(dates, close, today=None, *, gap_calendar_days=4,
                          jump_logret_threshold=0.075, stale_business_days=5) -> dict:
    """Reject invalid prices/dates; flag holiday gaps, large returns and staleness."""
    if not isinstance(gap_calendar_days, int) or gap_calendar_days < 1:
        raise E10PriceError("gap_calendar_days must be a positive integer")
    if (not math.isfinite(float(jump_logret_threshold)) or jump_logret_threshold <= 0
            or not isinstance(stale_business_days, int) or stale_business_days < 0):
        raise E10PriceError("Invalid warning/stale threshold")
    try:
        ordered_dates = [_parse_date(d) for d in dates]
    except (TypeError, E10PriceError) as exc:
        raise E10PriceError("Dates must be valid and strictly increasing") from exc
    prices = _prices_array(close)
    if len(ordered_dates) != len(prices):
        raise E10PriceError("Dates and Close lengths differ")
    if any(a >= b for a, b in zip(ordered_dates, ordered_dates[1:])):
        raise E10PriceError("Dates must be strictly increasing, with no duplicates")
    now_day = _parse_date(today) if today is not None else datetime.now(timezone(timedelta(hours=7))).date()
    if ordered_dates[-1] > now_day:
        raise E10PriceError("Last price session is in the future relative to today")
    last_dates = ordered_dates[-61:]
    last_prices = prices[-61:]
    warnings = []
    for before, after in zip(last_dates, last_dates[1:]):
        difference = (after - before).days
        if difference > gap_calendar_days:
            warnings.append({"code": "CALENDAR_GAP", "from": before.isoformat(),
                             "to": after.isoformat(), "days": difference,
                             "note": "Possible market holiday; exchange calendar not verified"})
    returns = np.diff(np.log(last_prices))
    for index in np.flatnonzero(np.abs(returns) > jump_logret_threshold):
        warnings.append({"code": "LARGE_LOG_RETURN", "date": last_dates[int(index) + 1].isoformat(),
                         "log_return": float(returns[index]), "threshold": float(jump_logret_threshold),
                         "note": "Possible unhandled corporate action; not a confirmed event"})
    age = _business_age(last_dates[-1], now_day)
    is_stale = age > stale_business_days
    if is_stale:
        warnings.append({"code": "STALE_DATA", "age_weekdays": age,
                         "threshold": stale_business_days,
                         "note": "Mon-Fri only; VN exchange holidays not considered"})
    return {"dates": ordered_dates, "close": prices, "warnings": warnings,
            "is_stale": is_stale, "age_weekdays": age}


def _canonical_close(value) -> str:
    """Canonical Close decimal: Decimal(str(value)), normalized fixed notation.

    Removes redundant decimal zeroes and never uses exponent notation; numeric
    100.000, 100 and 100.0 yield identical text. Values must be finite >0.
    The canonical decimal is based on the ORIGINAL input value, not np.float64
    rounding or an adjusted/scaled Close.
    """
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise E10PriceError("Cannot canonicalize Close") from exc
    if not dec.is_finite() or dec <= 0:
        raise E10PriceError("Cannot canonicalize invalid Close")
    return format(dec.normalize(), "f")


def source_close_sha256(dates, close) -> str:
    """SHA-256 contract for G3: LAST 61 Close only, in ascending date order.

    Input: dates and *original* unscaled Close values of equal length (>=61),
    strictly increasing with no duplicates. Each line is exactly
        YYYY-MM-DD:decimal
    where decimal is Decimal(str(original_close)).normalize() formatted with
    'f' (no exponent, no redundant trailing zeroes). Lines use ASCII colon and
    LF ('\\n'), with NO final newline; encoded UTF-8 before SHA-256.
    Example: 2026-04-06:12.3\\n2026-04-07:12.4 (for illustration only).
    This checksum proves reproducibility for a fixed 61-row input, not market
    source provenance or the corporate-action adjustment policy.
    """
    ordered_dates = [_parse_date(d) for d in dates]
    if len(ordered_dates) != len(close) or len(ordered_dates) < 61:
        raise E10PriceError("Source hash requires at least 61 matching dates and closes")
    if any(a >= b for a, b in zip(ordered_dates, ordered_dates[1:])):
        raise E10PriceError("Source hash requires increasing unique dates")
    payload = "\n".join(f"{d.isoformat()}:{_canonical_close(c)}"
                        for d, c in zip(ordered_dates[-61:], close[-61:]))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def predict(symbol, dates, close, artifact, today=None) -> dict:
    """Compute E10 without touching databases, forecasts or other models."""
    if symbol not in SYMBOLS:
        raise E10PriceError("Unsupported E10 symbol")
    if not isinstance(artifact, dict) or artifact.get("_verified_sha256") != PINNED_ARTIFACT_SHA256:
        raise E10ArtifactError("Only a SHA-256-verified artifact is accepted")
    validated = validate_price_series(dates, close, today)
    features = compute_rv_features(validated["close"])
    params = artifact["per_symbol"][symbol]
    weights = np.asarray(params["coef"], dtype=np.float64)
    x = np.asarray([features[name] for name in FEATURES], dtype=np.float64)
    pred_log = float(np.float64(params["intercept"]) + np.dot(weights, x))
    vol_daily = float(np.exp(np.float64(pred_log)) - np.float64(1e-4))
    if not math.isfinite(pred_log) or not math.isfinite(vol_daily) or vol_daily < 0.0:
        raise E10PriceError("Nonfinite or negative E10 prediction")
    ordered_dates = validated["dates"]
    return {
        "symbol": symbol, "as_of": ordered_dates[-1].isoformat(), "horizon": 5,
        "model_name": "HAR_OLS", "experiment_id": artifact["experiment_id"],
        "artifact_version": artifact["artifact_version"],
        "artifact_sha256": artifact["_verified_sha256"],
        **features, "predicted_log_volatility": pred_log,
        "predicted_volatility": vol_daily, "volatility_unit": VOLATILITY_UNIT,
        "trained_until": params["trained_until_feature_date"],
        "research_status": RESEARCH_STATUS,
        "is_stale": validated["is_stale"], "warnings": validated["warnings"],
        "input_close_count": len(validated["close"]),
        "input_first_date": ordered_dates[0].isoformat(),
        "input_last_date": ordered_dates[-1].isoformat(),
        "source_close_sha256": source_close_sha256(ordered_dates, close),
    }


def verify_parity(artifact, atol=1e-8) -> dict:
    """Offline regression vectors from Fold 3 only; no DB consistency is claimed."""
    if not isinstance(artifact, dict) or artifact.get("_verified_sha256") != PINNED_ARTIFACT_SHA256:
        raise E10ArtifactError("Parity needs a verified artifact")
    if not math.isfinite(atol) or atol < 0:
        raise ValueError("Invalid parity tolerance")
    details = []
    for symbol in SYMBOLS:
        params = artifact["per_symbol"][symbol]
        for vec in artifact["parity_vectors"][symbol]:
            feat = compute_rv_features(vec["close"])
            x = np.asarray([feat[k] for k in FEATURES], dtype=np.float64)
            pred_log = float(float(params["intercept"]) + np.dot(np.asarray(params["coef"], dtype=np.float64), x))
            vol = float(np.exp(np.float64(pred_log)) - np.float64(1e-4))
            measures = {**feat, "pred_log": pred_log, "vol_daily": vol}
            delta = {key: abs(value - float(vec[key])) for key, value in measures.items()}
            valid = all(math.isfinite(value) and value <= atol for value in delta.values())
            details.append({"symbol": symbol, "as_of": vec["as_of"],
                            "passed": valid, "abs_differences": delta})
    passed = sum(1 for vec in details if vec["passed"])
    return {"passed": passed, "total": len(details), "all_pass": passed == 10,
            "atol": atol, "vectors": details,
            "scope_note": "Artifact Fold 3 parity only; not DB/Colab consistency evidence"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="E10 HAR_OLS offline artifact parity selftest")
    parser.add_argument("--selftest", action="store_true", help="Verify all 10 artifact parity vectors")
    parser.add_argument("--artifact", type=Path, default=artifact_path_from_environment())
    opts = parser.parse_args(argv)
    if not opts.selftest:
        parser.print_help()
        return 2
    try:
        artifact = load_artifact(opts.artifact)
        report = verify_parity(artifact)
    except (E10ArtifactError, E10PriceError, ValueError) as exc:
        print(f"E10 SELFTEST STOP: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("E10 HAR_OLS offline parity | artifact_sha256=" + artifact["_verified_sha256"])
    for vec in report["vectors"]:
        print(f"{vec['symbol']} {vec['as_of']}: {'PASS' if vec['passed'] else 'FAIL'}"
              f" max_abs_diff={max(vec['abs_differences'].values()):.3e}")
    print(f"E10 PARITY: {report['passed']}/{report['total']} "
          f"{'PASS' if report['all_pass'] else 'FAIL'}; research_status={RESEARCH_STATUS}")
    print("Offline artifact parity does not establish PostgreSQL/Colab consistency.")
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
