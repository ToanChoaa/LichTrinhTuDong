from datetime import date, datetime
from decimal import Decimal
from functools import wraps

from flask import g, jsonify
from flask_jwt_extended import get_jwt_identity, verify_jwt_in_request
from flask_jwt_extended.exceptions import JWTExtendedException
from jwt.exceptions import PyJWTError

from app.extensions import db
from app.models import NguoiDung, CoPhieu


def success(data, status=200):
    return jsonify({"data": data, "error": None}), status


def error(message, status=400):
    return jsonify({"data": None, "error": message}), status


def serialize_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def model_to_dict(obj, fields):
    return {field: serialize_value(getattr(obj, field)) for field in fields}


def get_stock_or_error(ky_hieu):
    stock = CoPhieu.query.filter_by(ky_hieu=ky_hieu.upper()).first()
    if not stock:
        return None, error("Không tìm thấy cổ phiếu", 404)
    return stock, None


LOGIN_REQUIRED_MESSAGE = "Cần đăng nhập"


def authenticate_request():
    """Xác thực request bằng cookie JWT và tra CSDL.

    Trả (user, None) nếu hợp lệ, hoặc (None, response_401).
    Tài khoản không tồn tại hoặc dang_hoat_dong=false cũng là 401 để token cũ mất hiệu lực ngay.
    """
    cached = getattr(g, "current_user", None)
    if cached is not None:
        return cached, None
    try:
        verify_jwt_in_request()
        user_id = int(get_jwt_identity())
    except (JWTExtendedException, PyJWTError, TypeError, ValueError):
        return None, error(LOGIN_REQUIRED_MESSAGE, 401)
    user = db.session.get(NguoiDung, user_id)
    if user is None or not user.dang_hoat_dong:
        return None, error(LOGIN_REQUIRED_MESSAGE, 401)
    g.current_user = user
    return user, None


def current_user():
    """Người dùng của request hiện tại (đã được xác thực), hoặc None."""
    return getattr(g, "current_user", None)


def current_user_id():
    """ma_nguoi_dung suy ra từ phiên đăng nhập. Dùng cho route chat sau này; KHÔNG nhận từ client."""
    user = current_user()
    if user is None:
        raise RuntimeError("current_user_id() gọi ngoài route đã xác thực")
    return user.ma_nguoi_dung


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        _, err = authenticate_request()
        if err is not None:
            return err
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user, err = authenticate_request()
        if err is not None:
            return err
        if not user.vai_tro or user.vai_tro.ky_hieu != "admin":
            return error("Bạn không có quyền admin", 403)
        return fn(*args, **kwargs)

    return wrapper
