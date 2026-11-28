from datetime import date, timedelta
from statistics import mean, stdev

from flask import Blueprint, request

from app.models import ChiBaoKyThuat, GiaCoPhieu
from app.routes.common import error, get_stock_or_error, model_to_dict, success

bp = Blueprint("analysis", __name__, url_prefix="/api/co-phieu/<ky_hieu>")

INDICATOR_FIELDS = [
    "ma_chi_bao", "ma_co_phieu", "ngay_giao_dich", "ma_20", "sma_50", "ema_20",
    "rsi_14", "macd", "macd_signal", "bb_upper", "bb_lower", "bb_width", "atr_14",
    "atr_pct", "obv", "do_lech_chuan_20", "gia_so_voi_sma50", "mfi_14", "ngay_tao",
]


def _parse_date(value, name):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} phải có định dạng YYYY-MM-DD")


@bp.get("/chi-bao")
def indicators(ky_hieu):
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
        ChiBaoKyThuat.query
        .filter(
            ChiBaoKyThuat.ma_co_phieu == stock.ma_co_phieu,
            ChiBaoKyThuat.ngay_giao_dich >= from_date,
            ChiBaoKyThuat.ngay_giao_dich <= to_date,
        )
        .order_by(ChiBaoKyThuat.ngay_giao_dich.asc())
        .all()
    )
    return success([model_to_dict(row, INDICATOR_FIELDS) for row in rows])


@bp.get("/thong-ke")
def statistics(ky_hieu):
    stock, err = get_stock_or_error(ky_hieu)
    if err:
        return err
    try:
        n = int(request.args.get("so_phien", request.args.get("n", 30)))
    except ValueError:
        return error("so_phien phải là số nguyên", 400)
    if n < 2 or n > 1000:
        return error("so_phien phải nằm trong khoảng 2..1000", 400)

    rows = (
        GiaCoPhieu.query
        .filter_by(ma_co_phieu=stock.ma_co_phieu)
        .order_by(GiaCoPhieu.ngay_giao_dich.desc())
        .limit(n)
        .all()
    )
    rows = list(reversed(rows))
    closes = [float(row.gia_dong_cua) for row in rows]
    returns = [(closes[i] / closes[i - 1]) - 1 for i in range(1, len(closes)) if closes[i - 1] != 0]

    avg_return = mean(returns) if returns else None
    volatility = stdev(returns) if len(returns) >= 2 else None
    return success({
        "ky_hieu": stock.ky_hieu,
        "so_phien_yeu_cau": n,
        "so_phien_thuc_te": len(rows),
        "loi_nhuan_trung_binh": avg_return,
        "do_lech_chuan": volatility,
        "volatility": volatility,
    })
