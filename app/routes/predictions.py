from flask import Blueprint, request

from app.models import DuDoan, MoHinhML, TinHieuGiaoDich
from app.routes.common import error, get_stock_or_error, model_to_dict, success

bp = Blueprint("predictions", __name__, url_prefix="/api/co-phieu/<ky_hieu>")

PREDICTION_FIELDS = [
    "ma_du_doan", "ma_mo_hinh", "ma_co_phieu", "ngay_du_doan", "loai_chu_ky",
    "so_ngay_du_bao", "ngay_muc_tieu", "loi_nhuan_du_doan", "xu_huong_du_doan",
    "muc_rui_ro", "ngay_tao",
]
SIGNAL_FIELDS = [
    "ma_tin_hieu", "ma_mo_hinh", "ma_co_phieu", "ngay_tin_hieu", "tin_hieu",
    "nguong_tang", "nguong_giam", "loi_nhuan_du_doan", "ngay_tao",
]


@bp.get("/du-bao/moi-nhat")
def latest_prediction(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err

    model = (
        MoHinhML.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu, la_mo_hinh_tot_nhat=True)
        .order_by(MoHinhML.ngay_huan_luyen.desc())
        .first()
    )
    if not model:
        return error("Chưa có mô hình tốt nhất cho cổ phiếu này", 404)

    row = (
        DuDoan.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu, ma_mo_hinh=model.ma_mo_hinh)
        .order_by(DuDoan.ngay_du_doan.desc(), DuDoan.ma_du_doan.desc())
        .first()
    )
    if not row:
        return error("Chưa có dữ liệu dự báo", 404)
    return success(model_to_dict(row, PREDICTION_FIELDS))


@bp.get("/tin-hieu")
def trading_signals(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    try:
        n = int(request.args.get("so_ngay", 7))
    except ValueError:
        return error("so_ngay phải là số nguyên", 400)
    if n < 1 or n > 365:
        return error("so_ngay phải nằm trong khoảng 1..365", 400)

    rows = (
        TinHieuGiaoDich.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu)
        .order_by(TinHieuGiaoDich.ngay_tin_hieu.desc(), TinHieuGiaoDich.ma_tin_hieu.desc())
        .limit(n)
        .all()
    )
    return success([model_to_dict(row, SIGNAL_FIELDS) for row in rows])
