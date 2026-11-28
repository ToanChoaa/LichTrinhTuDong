"""G7a: read-only GET /api/risk-return/latest (E02 median return vs E10 volatility).

Chi đọc: không suy luận, không ghi DB. Bản ghi E10 lấy từ e10_repository.get_history
và định dạng bằng e10_api._to_output (giống hệt /api/volatility/*); dòng E02 định dạng
bằng api._to_output (import trễ để tránh import vòng). `derived` là phần duy nhất mới.
"""
from __future__ import annotations

import logging
import math
import statistics

from flask import Blueprint, jsonify, request

from . import config, e10_api, e10_repository
from .e10_input_policy import safe_e10_error


_LOGGER = logging.getLogger(__name__)
risk_return_bp = Blueprint('risk_return', __name__, url_prefix='/api/risk-return')

_E10_CANDIDATES = 10
_SIGMA_MIN = 1e-6
_META = {
    'research_status': 'dev_pass_unconfirmed',
    'notes': [
        'z_score là tỷ lệ mô tả hai đầu ra, không phải xác suất',
        'Dải ±σ không phải khoảng tin cậy',
        'E02 và E10 chưa được xác nhận độc lập',
        'Đây không phải khuyến nghị đầu tư',
    ],
}
_ASSUMPTIONS = [
    'sigma_5d = sigma_daily*sqrt(5): giả định lợi suất các ngày độc lập',
    'sigma_annualized = sigma_daily*sqrt(252): chỉ để hiển thị quy đổi',
]

# Cột/thứ tự khớp api._BASE_QUERY để dùng lại api._to_output nguyên vẹn.
_E02_SELECT = '''c.ky_hieu, m2.model_name, d.ngay_du_doan, d.ngay_muc_tieu,
    d.loi_nhuan_du_doan, d.xu_huong_du_doan::text, d.muc_rui_ro::text,
    m2.trained_until, m2.warnings, m2.descriptive_risk,
    m2.target_date_estimated, m2.experiment_id, m2.bundle_sha256
    FROM du_doan d JOIN co_phieu c ON c.ma_co_phieu=d.ma_co_phieu
    JOIN stocktrain_prediction_meta m2 ON m2.ma_du_doan=d.ma_du_doan'''
# Bản mới nhất của từng (mô hình, ngày) trong các ngày E10 ứng viên.
_Q_BY_DATES = ('SELECT DISTINCT ON (m2.model_name, d.ngay_du_doan) ' + _E02_SELECT
               + ' WHERE c.ky_hieu=%s AND d.ngay_du_doan=ANY(%s::date[])'
               + ' ORDER BY m2.model_name, d.ngay_du_doan, d.ma_du_doan DESC')
# Giống /api/predictions/latest cho một mã.
_Q_LATEST = ('SELECT DISTINCT ON (c.ky_hieu, m2.model_name) ' + _E02_SELECT
             + ' WHERE c.ky_hieu=%s'
             + ' ORDER BY c.ky_hieu, m2.model_name, d.ngay_du_doan DESC, d.ma_du_doan DESC')


def _r4(x):
    return None if x is None else round(float(x), 4)


def compute_derived(returns, sigma_d, vol20=None, percentile=None):
    """returns: predicted_return thô (phân số) của các mô hình E02 trong ngày chung.
    sigma_d: E10 predicted_volatility (phân số/ngày). Trả (derived, context|None)."""
    r = [float(x) * 100.0 for x in returns]
    med = statistics.median(r)
    s5_frac = sigma_d * math.sqrt(5)
    s5 = s5_frac * 100.0
    z = None if s5_frac < _SIGMA_MIN else med / s5
    same = None if med == 0 else sum(1 for x in r if x * med > 0)
    derived = {
        'horizon_sessions': 5,
        'return_median_pct': _r4(med),
        'return_min_pct': _r4(min(r)),
        'return_max_pct': _r4(max(r)),
        'model_agreement': {'same_sign_as_median': same, 'total': len(r)},
        'sigma_daily_pct': _r4(sigma_d * 100.0),
        'sigma_5d_pct': _r4(s5),
        'sigma_annualized_pct': _r4(sigma_d * math.sqrt(252) * 100.0),
        'z_score': _r4(z),
        'band_1sigma_pct': [_r4(med - s5), _r4(med + s5)],
        'band_2sigma_pct': [_r4(med - 2 * s5), _r4(med + 2 * s5)],
        'assumptions': list(_ASSUMPTIONS),
    }
    context = None
    if (isinstance(vol20, (int, float)) and isinstance(percentile, (int, float))
            and math.isfinite(vol20) and math.isfinite(percentile) and vol20 > 0):
        context = {
            'volatility_20_pct': _r4(vol20 * 100.0),
            'historical_percentile': _r4(percentile),
            'e10_over_vol20': _r4(sigma_d / vol20),
        }
    return derived, context


def _read_e10(symbol):
    conn = config.connection()
    try:
        return e10_repository.get_history(conn, symbol, _E10_CANDIDATES)
    finally:
        conn.close()


def _read_e02(symbol, dates):
    """Một kết nối riêng, chỉ đọc. Trả (rows theo ngày chung, rows mới nhất | None)."""
    conn = config.connection()
    try:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            by_dates = []
            if dates:
                cur.execute(_Q_BY_DATES, (symbol, list(dates)))
                by_dates = list(cur.fetchall())
            latest = None
            if not by_dates:
                cur.execute(_Q_LATEST, (symbol,))
                latest = list(cur.fetchall())
        return by_dates, latest
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def _e02_format(rows):
    from .api import _to_output  # import trễ: tránh import vòng với api.py
    return [_to_output(row) for row in rows]


def _body(symbol, *, as_of, aligned, reason, used_latest, e02, e10, derived, context=False):
    body = {'symbol': symbol, 'as_of': as_of, 'aligned': aligned, 'reason': reason,
            'used_latest_e10': used_latest, 'e02': e02, 'e10': e10,
            'derived': derived, 'meta': _META}
    if context is not False:  # chỉ nhánh thành công mới có khối context (có thể null)
        body['context'] = context
    return body


def _e02_block(predictions):
    return {'count': len(predictions), 'predictions': predictions}


def _build(symbol):
    today = e10_api._today_vn()
    table_missing = False
    try:
        raw = _read_e10(symbol)
    except Exception as exc:
        if getattr(exc, 'pgcode', None) != '42P01':
            raise
        raw, table_missing = [], True
    by_date, order = {}, []
    for record in (e10_api._to_output(row, today) for row in raw):
        if record['as_of'] not in by_date:  # get_history đã sắp mới → cũ
            by_date[record['as_of']] = record
            order.append(record['as_of'])
    e02_rows, e02_latest = _read_e02(symbol, order)
    e02_all = _e02_format(e02_rows)
    grouped = {}
    for item in e02_all:
        grouped.setdefault(str(item['as_of']), []).append(item)
    chosen = next((d for d in order if d in grouped), None)

    if chosen is not None:
        e10 = by_date[chosen]
        e02 = _e02_block(grouped[chosen])
        used_latest = chosen == order[0]
        if e10['is_stale']:
            return _body(symbol, as_of=chosen, aligned=False, reason='E10_STALE',
                         used_latest=used_latest, e02=e02, e10=e10, derived=None)
        preds = e02['predictions']
        risk = preds[0].get('descriptive_risk')
        risk = risk if isinstance(risk, dict) else {}
        derived, context = compute_derived(
            [p['predicted_return'] for p in preds], float(e10['predicted_volatility']),
            risk.get('Volatility_20'), risk.get('historical_percentile'))
        return _body(symbol, as_of=chosen, aligned=True, reason=None, used_latest=used_latest,
                     e02=e02, e10=e10, derived=derived, context=context)

    latest = _e02_format(e02_latest or [])
    e10 = by_date[order[0]] if order else None
    if not order:
        reason = 'E10_TABLE_NOT_FOUND' if table_missing else 'NO_E10_PREDICTION'
    elif not latest:
        reason = 'NO_E02_PREDICTION'
    else:
        reason = 'AS_OF_MISMATCH'
    return _body(symbol, as_of=None, aligned=False, reason=reason, used_latest=None,
                 e02=_e02_block(latest), e10=e10, derived=None)


@risk_return_bp.get('/latest')
def risk_return_latest():
    symbol = request.args.get('symbol', '').strip().upper()
    if symbol not in config.SYMBOLS:
        return jsonify({'error': 'symbol phải thuộc FPT, HPG, VCB, VNM, SSI'}), 400
    try:
        return jsonify(_build(symbol))
    except Exception as exc:
        try:
            detail = safe_e10_error(exc)
        except Exception:
            detail = type(exc).__name__
        _LOGGER.error('risk-return read failure: %s', detail)
        return jsonify({'error': 'database_unavailable'}), 503
