from flask import Blueprint

from app.models import ChiSoMoHinh, MoHinhML
from app.routes.common import error, get_stock_or_error, model_to_dict, success

bp = Blueprint("training", __name__, url_prefix="/api/co-phieu/<ky_hieu>/mo-hinh")

MODEL_FIELDS = [
    "ma_mo_hinh", "ma_co_phieu", "loai_mo_hinh", "so_ngay_du_bao", "hat_giong",
    "sieu_tham_so", "danh_sach_dac_trung", "ngay_bat_dau_train", "ngay_ket_thuc_train",
    "ngay_bat_dau_val", "ngay_ket_thuc_val", "ngay_bat_dau_test", "ngay_ket_thuc_test",
    "duong_dan_mo_hinh", "la_mo_hinh_tot_nhat", "ngay_huan_luyen",
]
METRIC_FIELDS = [
    "ma_chi_so", "ma_mo_hinh", "tap_du_lieu", "mae", "mse", "rmse", "r2",
    "do_chinh_xac_huong", "so_mau_huong", "p_value_do_chinh_xac_huong", "ngay_danh_gia",
]


@bp.get("/")
def models(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    rows = (
        MoHinhML.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu)
        .order_by(MoHinhML.ngay_huan_luyen.desc())
        .all()
    )
    return success([model_to_dict(row, MODEL_FIELDS) for row in rows])


@bp.get("/<int:ma_mo_hinh>/chi-so")
def metrics(ky_hieu, ma_mo_hinh):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    model = MoHinhML.query.filter_by(ma_mo_hinh=ma_mo_hinh, ma_co_phieu=stock.ma_co_phieu).first()
    if not model:
        return error("Không tìm thấy mô hình của cổ phiếu này", 404)

    rows = (
        ChiSoMoHinh.query
        .filter_by(ma_mo_hinh=ma_mo_hinh)
        .order_by(ChiSoMoHinh.ma_chi_so.asc())
        .all()
    )
    return success([model_to_dict(row, METRIC_FIELDS) for row in rows])
