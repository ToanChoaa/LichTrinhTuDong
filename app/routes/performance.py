"""Báo cáo hiệu suất mô hình dự báo (chỉ đọc).

Nguồn dữ liệu, theo thứ tự ưu tiên:
  1. Số LƯU SẴN trong chi_so_mo_hinh (nếu bảng có dòng cho mô hình đó, trên tập dữ liệu được chọn).
  2. Nếu chưa có và tập là TEST: TÍNH TRỰC TIẾP từ cặp (dự báo, thực tế) của các dự báo đã lưu trong du_doan.
     - dự báo  = du_doan.loi_nhuan_du_doan (lợi nhuận thô sau so_ngay_du_bao phiên, mô hình E02 T0_raw_return)
     - thực tế = gia_dong_cua(phiên thứ so_ngay_du_bao sau ngày dự báo) / gia_dong_cua(ngày dự báo) - 1
       (tính theo PHIÊN CÓ TRONG gia_co_phieu, không theo ngày_muc_tieu ước lượng thứ Hai-thứ Sáu)
     - chỉ dùng các dự báo đã có giá thực tế; ít hơn MIN_SAMPLES mẫu thì coi là chưa đủ dữ liệu.
Không ghi gì, không đổi cấu trúc CSDL, chỉ SELECT.

- GET /api/model-performance            : mọi tài khoản đã đăng nhập (guard mặc định bắt đăng nhập)
- GET /api/admin/models/performance     : chỉ admin (đăng ký trong admin.py, cùng dữ liệu)
Mã cổ phiếu hoặc mô hình chưa có chỉ số vẫn có một dòng với co_du_lieu=false ("Chưa có dữ liệu").

Công thức (e = dự báo - thực tế, n mẫu, a = thực tế):
  MAE = mean(|e|)   MSE = mean(e^2)   RMSE = sqrt(MSE)   R2 = 1 - sum(e^2) / sum((a - mean(a))^2)
  (R2 để trống khi mọi giá trị thực tế bằng nhau, vì mẫu số bằng 0.)
"""
import json
import math
from pathlib import Path

from flask import Blueprint, request
from sqlalchemy import text

from app.extensions import db
from app.routes.common import error, serialize_value, success

bp = Blueprint("performance", __name__, url_prefix="/api")

TAP_DU_LIEU = ("TRAIN", "VAL", "TEST")
LOAI_MO_HINH = ("LINEAR_REGRESSION", "RANDOM_FOREST", "XGBOOST", "SVR", "LSTM")
METRIC_FIELDS = ("mae", "mse", "rmse", "r2")
MIN_SAMPLES = 5  # ít hơn thế thì chưa đủ để tính chỉ số
SOURCE_STORED = "luu_san"
SOURCE_COMPUTED = "tinh_tu_du_bao"
SOURCE_BUNDLE = "bundle_walk_forward"

# Chỉ số kiểm định/kiểm thử do bundle E02 đã bàn giao (trung bình các fold walk-forward). Bundle KHÔNG có chỉ số TRAIN.
BUNDLE_ROOT = Path(__file__).resolve().parents[2] / "stocktrain_e02" / "bundle_v1_profit_export_only_NEW"
BUNDLE_FOLDER = {"LINEAR_REGRESSION": "LinearRegression", "RANDOM_FOREST": "RandomForest",
                 "XGBOOST": "XGBoost", "SVR": "SVM_SVR_", "LSTM": "LSTM"}
BUNDLE_SPLIT = {"VAL": "validation", "TEST": "test"}


def fetch_models(ky_hieu=None):
    """Mỗi cổ phiếu LEFT JOIN các mô hình đã huấn luyện (cổ phiếu chưa có mô hình vẫn xuất hiện một dòng)."""
    sql = text("""
        SELECT c.ma_co_phieu, c.ky_hieu, c.ten_cong_ty,
               m.ma_mo_hinh, m.loai_mo_hinh::text AS loai_mo_hinh, m.la_mo_hinh_tot_nhat, m.ngay_huan_luyen
        FROM co_phieu c
        LEFT JOIN mo_hinh_ml m ON m.ma_co_phieu = c.ma_co_phieu
        WHERE :ky_hieu IS NULL OR c.ky_hieu = :ky_hieu
        ORDER BY c.ky_hieu, m.loai_mo_hinh
    """)
    return [dict(r._mapping) for r in db.session.execute(sql, {"ky_hieu": ky_hieu})]


def fetch_metrics(tap_du_lieu):
    """Lần đánh giá mới nhất của mỗi mô hình trên tập dữ liệu được chọn (số lưu sẵn)."""
    sql = text("""
        SELECT DISTINCT ON (ma_mo_hinh)
               ma_mo_hinh, tap_du_lieu::text AS tap_du_lieu, mae, mse, rmse, r2,
               do_chinh_xac_huong, so_mau_huong, ngay_danh_gia
        FROM chi_so_mo_hinh
        WHERE tap_du_lieu::text = :tap
        ORDER BY ma_mo_hinh, ngay_danh_gia DESC
    """)
    return {r.ma_mo_hinh: dict(r._mapping) for r in db.session.execute(sql, {"tap": tap_du_lieu})}


def fetch_pairs(ky_hieu=None):
    """Mỗi dự báo đã lưu kèm giá đóng cửa ngày dự báo và giá đóng cửa sau đúng so_ngay_du_bao phiên (có thể NULL)."""
    sql = text("""
        WITH px AS (
            SELECT ma_co_phieu, ngay_giao_dich, gia_dong_cua,
                   row_number() OVER (PARTITION BY ma_co_phieu ORDER BY ngay_giao_dich) AS rn
            FROM gia_co_phieu)
        SELECT d.ma_mo_hinh, d.ngay_du_doan, d.loi_nhuan_du_doan,
               p0.gia_dong_cua AS gia_ngay_du_doan, p1.gia_dong_cua AS gia_thuc_te, p1.ngay_giao_dich AS ngay_thuc_te
        FROM du_doan d
        JOIN co_phieu c ON c.ma_co_phieu = d.ma_co_phieu
        LEFT JOIN px p0 ON p0.ma_co_phieu = d.ma_co_phieu AND p0.ngay_giao_dich = d.ngay_du_doan
        LEFT JOIN px p1 ON p1.ma_co_phieu = d.ma_co_phieu AND p1.rn = p0.rn + d.so_ngay_du_bao
        WHERE :ky_hieu IS NULL OR c.ky_hieu = :ky_hieu
        ORDER BY d.ma_mo_hinh, d.ngay_du_doan
    """)
    return [dict(r._mapping) for r in db.session.execute(sql, {"ky_hieu": ky_hieu})]


def load_bundle_metrics(tap_du_lieu, root=BUNDLE_ROOT):
    """{(ky_hieu, loai_mo_hinh): {mae,mse,rmse,r2}} đọc từ metrics.json của bundle; TRAIN hoặc thiếu tệp -> {}. Chỉ đọc."""
    split = BUNDLE_SPLIT.get(tap_du_lieu)
    if split is None or not Path(root).is_dir():
        return {}
    out = {}
    for path in Path(root).glob("*/H5/*/metrics.json"):
        symbol, folder = path.parts[-4], path.parts[-2]
        loai = next((k for k, v in BUNDLE_FOLDER.items() if v == folder), None)
        if loai is None:
            continue
        try:
            block = json.loads(path.read_text(encoding="utf-8"))["mean"][split]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        values = {f: _number(block.get(f.upper())) for f in METRIC_FIELDS}
        if any(v is not None for v in values.values()):
            out[(symbol, loai)] = values
    return out


def _number(value):
    value = serialize_value(value)
    return None if value is None else float(value)


def realized_return(price_at_forecast, price_after):
    """Lợi nhuận thực = giá sau / giá lúc dự báo - 1; None nếu thiếu giá hoặc giá lúc dự báo không dương."""
    p0, p1 = _number(price_at_forecast), _number(price_after)
    if p0 is None or p1 is None or p0 <= 0:
        return None
    return p1 / p0 - 1


def group_pairs(pair_rows):
    """{ma_mo_hinh: {'pairs': [(dự báo, thực tế)], 'last_date': ngày phiên thực tế mới nhất}} chỉ với dự báo đã có giá thực tế."""
    grouped = {}
    for row in pair_rows:
        actual = realized_return(row.get("gia_ngay_du_doan"), row.get("gia_thuc_te"))
        predicted = _number(row.get("loi_nhuan_du_doan"))
        if actual is None or predicted is None:
            continue
        entry = grouped.setdefault(row["ma_mo_hinh"], {"pairs": [], "last_date": None})
        entry["pairs"].append((predicted, actual))
        day = row.get("ngay_thuc_te")
        if day is not None and (entry["last_date"] is None or day > entry["last_date"]):
            entry["last_date"] = day
    return grouped


def compute_metrics(pairs):
    """MAE, MSE, RMSE, R2 từ các cặp (dự báo, thực tế). None khi không có mẫu; R2 None khi thực tế không đổi."""
    n = len(pairs)
    if n == 0:
        return {"mae": None, "mse": None, "rmse": None, "r2": None, "n": 0}
    errors = [p - a for p, a in pairs]
    mae = sum(abs(e) for e in errors) / n
    mse = sum(e * e for e in errors) / n
    mean_actual = sum(a for _, a in pairs) / n
    ss_tot = sum((a - mean_actual) ** 2 for _, a in pairs)
    r2 = None if ss_tot == 0 else 1 - sum(e * e for e in errors) / ss_tot
    return {"mae": mae, "mse": mse, "rmse": math.sqrt(mse), "r2": r2, "n": n}


def _round(value):
    return None if value is None else round(value, 6)


def shape_rows(model_rows, metrics_by_model, tap_du_lieu, computed_by_model=None, min_samples=MIN_SAMPLES, bundle_metrics=None):
    """Thuần (không CSDL): ghép mô hình với chỉ số. Số lưu sẵn thắng số tính từ dự báo; không bịa số."""
    computed_by_model = computed_by_model or {}
    bundle_metrics = bundle_metrics or {}
    rows = []
    for m in model_rows:
        model_id = m["ma_mo_hinh"]
        stored = metrics_by_model.get(model_id) if model_id is not None else None
        values = {f: _number(stored.get(f)) if stored else None for f in METRIC_FIELDS}
        mse_derived = False
        if values["mse"] is None and values["rmse"] is not None:
            values["mse"] = round(values["rmse"] ** 2, 6)
            mse_derived = True
        has_stored = any(values[f] is not None for f in METRIC_FIELDS)

        source, samples, evaluated = None, None, None
        if has_stored:
            source = SOURCE_STORED
            samples = stored.get("so_mau_huong")
            evaluated = serialize_value(stored.get("ngay_danh_gia"))
        else:
            live = computed_by_model.get(model_id) if model_id is not None else None
            if live:
                samples = len(live["pairs"])
                if samples >= min_samples:
                    metrics = compute_metrics(live["pairs"])
                    values = {f: _round(metrics[f]) for f in METRIC_FIELDS}
                    mse_derived = False
                    source = SOURCE_COMPUTED
                    evaluated = serialize_value(live["last_date"])
        if source is None:
            fallback = bundle_metrics.get((m["ky_hieu"], m["loai_mo_hinh"]))
            if fallback:
                values = {f: _round(fallback[f]) for f in METRIC_FIELDS}
                mse_derived = False
                source = SOURCE_BUNDLE
                samples = None
        rows.append({
            "ma_co_phieu": m["ma_co_phieu"],
            "ky_hieu": m["ky_hieu"],
            "ten_cong_ty": m["ten_cong_ty"],
            "ma_mo_hinh": model_id,
            "loai_mo_hinh": m["loai_mo_hinh"],
            "la_mo_hinh_tot_nhat": bool(m["la_mo_hinh_tot_nhat"]) if model_id is not None else False,
            "ngay_huan_luyen": serialize_value(m["ngay_huan_luyen"]),
            "tap_du_lieu": tap_du_lieu,
            **values,
            "do_chinh_xac_huong": _number(stored.get("do_chinh_xac_huong")) if (stored and has_stored) else None,
            "ngay_danh_gia": evaluated,
            "so_mau": samples,
            "nguon": source,
            "mse_tinh_tu_rmse": mse_derived,
            "co_du_lieu": any(values[f] is not None for f in METRIC_FIELDS),
        })
    order = {name: i for i, name in enumerate(LOAI_MO_HINH)}
    rows.sort(key=lambda r: (r["ky_hieu"], order.get(r["loai_mo_hinh"], 99)))
    return rows


def build_performance(args):
    """Trả (payload, None) hoặc (None, response_lỗi). Dùng chung cho route người dùng và route admin."""
    ky_hieu = (args.get("ky_hieu") or "").strip().upper() or None
    if ky_hieu is not None and (len(ky_hieu) > 10 or not ky_hieu.isalnum()):
        return None, error("Mã cổ phiếu không hợp lệ", 400)
    tap = (args.get("tap_du_lieu") or "TEST").strip().upper()
    if tap not in TAP_DU_LIEU:
        return None, error("tap_du_lieu phải là TRAIN, VAL hoặc TEST", 400)
    # Số tính từ dự báo thực tế chỉ có ý nghĩa như tập TEST (ngoài mẫu huấn luyện); TRAIN/VAL chỉ lấy số lưu sẵn.
    computed = group_pairs(fetch_pairs(ky_hieu)) if tap == "TEST" else {}
    rows = shape_rows(fetch_models(ky_hieu), fetch_metrics(tap), tap, computed, bundle_metrics=load_bundle_metrics(tap))
    return {
        "tap_du_lieu": tap,
        "so_mau_toi_thieu": MIN_SAMPLES,
        "tong_so_dong": len(rows),
        "so_dong_co_du_lieu": sum(1 for r in rows if r["co_du_lieu"]),
        "so_dong_tinh_tu_du_bao": sum(1 for r in rows if r["nguon"] == SOURCE_COMPUTED),
        "rows": rows,
    }, None


@bp.get("/model-performance")
def model_performance():
    payload, err = build_performance(request.args)
    return err if err is not None else success(payload)
