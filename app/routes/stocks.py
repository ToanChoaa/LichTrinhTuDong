from datetime import date, timedelta

from flask import Blueprint, request
from sqlalchemy.dialects.postgresql import insert
from vnstock import Quote

from app.extensions import db
from app.models import CoPhieu, GiaCoPhieu
from app.routes.common import admin_required, error, get_stock_or_error, model_to_dict, success

bp = Blueprint("stocks", __name__, url_prefix="/api/co-phieu")

STOCK_FIELDS = ["ma_co_phieu", "ky_hieu", "ten_cong_ty", "san_giao_dich", "nganh", "dang_hoat_dong", "ngay_tao"]
PRICE_FIELDS = ["ma_gia", "ma_co_phieu", "ngay_giao_dich", "gia_mo_cua", "gia_cao_nhat", "gia_thap_nhat", "gia_dong_cua", "khoi_luong", "nguon", "ngay_tao"]


def _parse_date(value, field_name):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field_name} phải có định dạng YYYY-MM-DD")


@bp.get("/")
def list_stocks():
    rows = CoPhieu.query.filter_by(dang_hoat_dong=True).order_by(CoPhieu.ky_hieu.asc()).all()
    return success([model_to_dict(row, STOCK_FIELDS) for row in rows])


@bp.get("/<ky_hieu>/gia")
def stock_prices(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    try:
        to_date = _parse_date(request.args.get("to"), "to") or date.today()
        from_date = _parse_date(request.args.get("from"), "from") or (to_date - timedelta(days=90))
    except ValueError as exc:
        return error(str(exc), 400)
    if from_date > to_date:
        return error("from không được lớn hơn to", 400)

    rows = (
        GiaCoPhieu.query
        .filter(
            GiaCoPhieu.ma_co_phieu == stock.ma_co_phieu,
            GiaCoPhieu.ngay_giao_dich >= from_date,
            GiaCoPhieu.ngay_giao_dich <= to_date,
        )
        .order_by(GiaCoPhieu.ngay_giao_dich.asc())
        .all()
    )
    return success([model_to_dict(row, PRICE_FIELDS) for row in rows])


@bp.post("/<ky_hieu>/cap-nhat")
@admin_required
def update_stock_prices(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err

    end_date = date.today()
    start_date = end_date - timedelta(days=10)
    try:
        quote = Quote(symbol=stock.ky_hieu, source="KBS")
        df = quote.history(start=start_date.isoformat(), end=end_date.isoformat(), interval="1D")
    except Exception as exc:
        return error(f"Không lấy được dữ liệu từ vnstock: {exc}", 502)

    if df is None or df.empty:
        return success({"ky_hieu": stock.ky_hieu, "so_ban_ghi": 0})

    if "time" in df.columns:
        df = df.rename(columns={"time": "ngay_giao_dich"})

    values = []
    required_cols = {"ngay_giao_dich", "open", "high", "low", "close", "volume"}
    if not required_cols.issubset(df.columns):
        return error("Dữ liệu vnstock thiếu cột giá bắt buộc", 502)

    for row in df.itertuples(index=False):
        trade_date = getattr(row, "ngay_giao_dich")
        if hasattr(trade_date, "date"):
            trade_date = trade_date.date()
        values.append({
            "ma_co_phieu": stock.ma_co_phieu,
            "ngay_giao_dich": trade_date,
            "gia_mo_cua": float(getattr(row, "open")),
            "gia_cao_nhat": float(getattr(row, "high")),
            "gia_thap_nhat": float(getattr(row, "low")),
            "gia_dong_cua": float(getattr(row, "close")),
            "khoi_luong": int(getattr(row, "volume")),
            "nguon": "KBS",
        })

    stmt = insert(GiaCoPhieu).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[GiaCoPhieu.ma_co_phieu, GiaCoPhieu.ngay_giao_dich],
        set_={
            "gia_mo_cua": stmt.excluded.gia_mo_cua,
            "gia_cao_nhat": stmt.excluded.gia_cao_nhat,
            "gia_thap_nhat": stmt.excluded.gia_thap_nhat,
            "gia_dong_cua": stmt.excluded.gia_dong_cua,
            "khoi_luong": stmt.excluded.khoi_luong,
            "nguon": stmt.excluded.nguon,
        },
    )
    db.session.execute(stmt)
    db.session.commit()
    return success({"ky_hieu": stock.ky_hieu, "so_ban_ghi": len(values)})
