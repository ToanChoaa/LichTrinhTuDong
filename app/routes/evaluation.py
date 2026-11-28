from collections import defaultdict

from flask import Blueprint

from app.models import ChiSoMoHinh, KetQuaBacktest, MoHinhML
from app.routes.common import get_stock_or_error, model_to_dict, success

bp = Blueprint("evaluation", __name__, url_prefix="/api/co-phieu/<ky_hieu>")

BACKTEST_FIELDS = [
    "ma_ket_qua", "ma_mo_hinh", "ma_co_phieu", "so_fold", "che_do_thi_truong",
    "ngay_bat_dau_test", "ngay_ket_thuc_test", "loi_nhuan_chien_luoc_gop",
    "loi_nhuan_chien_luoc_rong", "loi_nhuan_benchmark", "alpha", "so_giao_dich",
    "so_lenh_mua", "so_lenh_ban", "so_lenh_giu", "ty_le_phi_giao_dich", "ngay_tao",
]
COMPARE_FIELDS = [
    "ma_chi_so", "ma_mo_hinh", "tap_du_lieu", "mae", "mse", "rmse", "r2",
    "do_chinh_xac_huong", "so_mau_huong", "p_value_do_chinh_xac_huong", "ngay_danh_gia",
]


@bp.get("/backtest")
def backtest(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    rows = (
        KetQuaBacktest.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu)
        .order_by(KetQuaBacktest.ma_mo_hinh.asc(), KetQuaBacktest.so_fold.asc())
        .all()
    )
    grouped = defaultdict(list)
    for row in rows:
        grouped[str(row.ma_mo_hinh)].append(model_to_dict(row, BACKTEST_FIELDS))
    return success(dict(grouped))


@bp.get("/so-sanh")
def compare_models(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err

    rows = (
        ChiSoMoHinh.query
        .join(MoHinhML, ChiSoMoHinh.ma_mo_hinh == MoHinhML.ma_mo_hinh)
        .filter(MoHinhML.ma_co_phieu == stock.ma_co_phieu, ChiSoMoHinh.tap_du_lieu == "TEST")
        .order_by(MoHinhML.loai_mo_hinh.asc(), MoHinhML.ngay_huan_luyen.desc())
        .all()
    )

    result = []
    for metric in rows:
        model = metric.mo_hinh
        item = model_to_dict(metric, COMPARE_FIELDS)
        item["loai_mo_hinh"] = model.loai_mo_hinh
        item["la_mo_hinh_tot_nhat"] = model.la_mo_hinh_tot_nhat
        item["ngay_huan_luyen"] = model_to_dict(model, ["ngay_huan_luyen"])["ngay_huan_luyen"]
        result.append(item)
    return success(result)
