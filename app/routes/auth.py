import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, request
from flask_jwt_extended import create_access_token, set_access_cookies, unset_jwt_cookies
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models import NguoiDung, TokenXacThuc, VaiTro
from app.routes.common import (
    current_user,
    error,
    login_required,
    model_to_dict,
    success,
)
from app.security import (
    PASSWORD_MAX,
    PASSWORD_MIN,
    EMAIL_MAX,
    get_security,
    validate_email,
    PASSWORD_RULE_MESSAGE,
    validate_password,
    validate_username,
)

bp = Blueprint("auth", __name__, url_prefix="/api/auth")
# Quản lý người dùng (admin) nằm ở app/routes/admin.py: /api/admin/users*.

ROLES = ("admin", "user")
LOGIN_FAILED_MESSAGE = "Sai tên đăng nhập hoặc mật khẩu"
DUPLICATE_MESSAGE = "Không thể tạo tài khoản với thông tin này"
# Quên mật khẩu: người dùng chỉ gửi yêu cầu; quản trị viên thấy trong /api/admin/password-requests và đặt lại.
FORGOT_REQUEST_MESSAGE = "Nếu tài khoản tồn tại, yêu cầu đã được gửi tới quản trị viên. Hãy liên hệ quản trị viên để nhận mật khẩu mới."
REQUEST_KIND = "forgot_request"  # loai trong bảng token_xac_thuc (dùng lại, không cần migration mới)
REQUEST_TTL = timedelta(days=30)
DEFAULT_RESET_PASSWORD = "123456"
_dummy_hash = None


def _get_dummy_hash():
    """Hash giả để thời gian xử lý không phụ thuộc việc tài khoản có tồn tại hay không."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = generate_password_hash(secrets.token_urlsafe(16))
    return _dummy_hash


def _now():
    return datetime.now(timezone.utc)


def _too_many(seconds):
    resp, status = error("Quá nhiều lần thử. Vui lòng thử lại sau.", 429)
    resp.headers["Retry-After"] = str(seconds)
    return resp, status


def _user_dict(user):
    data = model_to_dict(
        user,
        ["ma_nguoi_dung", "ten_dang_nhap", "email", "ho_ten", "dang_hoat_dong", "email_da_xac_thuc",
         "ngay_tao", "ngay_cap_nhat", "dang_nhap_lan_cuoi"],
    )
    data["vai_tro"] = user.vai_tro.ky_hieu if user.vai_tro else None
    return data


def _hash_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _request_rate_limited(key_part):
    sec = get_security()
    keys = (f"forgot-ip|{sec.client_ip()}", f"forgot-id|{key_part}")
    for key in keys:
        wait = sec.register_limiter.retry_after(key)
        if wait:
            return wait
    for key in keys:
        sec.register_limiter.hit(key)
    return 0


def _validate_new_user(payload):
    """Trả (dict đã chuẩn hóa, None) hoặc (None, response). KHÔNG đọc trường vai trò từ client ở đây."""
    username = str(payload.get("ten_dang_nhap") or "").strip()
    email = str(payload.get("email") or "").strip().lower()
    password = payload.get("password")
    ho_ten = str(payload.get("ho_ten") or "").strip() or None
    if not validate_username(username):
        return None, error("Tên đăng nhập gồm 3-50 ký tự: chữ, số, '.', '_', '-'", 400)
    if not validate_email(email):
        return None, error(f"Email không hợp lệ (tối đa {EMAIL_MAX} ký tự)", 400)
    if not validate_password(password):
        return None, error(f"Mật khẩu phải có {PASSWORD_MIN}-{PASSWORD_MAX} ký tự, {PASSWORD_RULE_MESSAGE}", 400)
    if ho_ten is not None and len(ho_ten) > 100:
        return None, error("Họ tên tối đa 100 ký tự", 400)
    return {"username": username, "email": email, "password": password, "ho_ten": ho_ten}, None


def _create_user(data, role, verified=True):
    """Tạo người dùng; trả (user, None) hoặc (None, True) nếu trùng tên đăng nhập/email.

    Không còn xác thực email: chỉ kiểm tra định dạng, nên cột email_da_xac_thuc luôn là true."""
    exists = NguoiDung.query.filter(
        or_(
            func.lower(NguoiDung.ten_dang_nhap) == data["username"].lower(),
            func.lower(NguoiDung.email) == data["email"],
        )
    ).first()
    if exists:
        return None, True
    user = NguoiDung(
        ten_dang_nhap=data["username"],
        email=data["email"],
        mat_khau_bam=generate_password_hash(data["password"]),
        ho_ten=data["ho_ten"],
        ma_vai_tro=role.ma_vai_tro,
        email_da_xac_thuc=bool(verified),
    )
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:  # race condition: ràng buộc UNIQUE của CSDL quyết định
        db.session.rollback()
        return None, True
    return user, None


@bp.post("/register")
def register():
    sec = get_security()
    ip = sec.client_ip()
    wait = sec.register_limiter.retry_after(ip)
    if wait:
        return _too_many(wait)
    sec.register_limiter.hit(ip)

    payload = request.get_json(silent=True) or {}
    data, err = _validate_new_user(payload)
    if err is not None:
        return err

    # Vai trò do máy chủ gán cứng; bỏ qua mọi vai_tro/ma_vai_tro do client gửi.
    role = VaiTro.query.filter_by(ky_hieu="user").first()
    if role is None:
        return error("Hệ thống chưa sẵn sàng", 503)
    user, duplicate = _create_user(data, role)
    if duplicate:
        return error(DUPLICATE_MESSAGE, 409)
    return success(_user_dict(user), 201)


@bp.post("/login")
def login():
    sec = get_security()
    ip = sec.client_ip()
    payload = request.get_json(silent=True) or {}
    identifier = str(payload.get("ten_dang_nhap") or "").strip()
    password = payload.get("password")
    if not identifier or not isinstance(password, str) or not password:
        return error("Cần ten_dang_nhap và password", 400)

    user_key = f"{identifier.lower()[:100]}|{ip}"
    wait = max(sec.login_limiter.retry_after(user_key), sec.ip_limiter.retry_after(ip))
    if wait:
        return _too_many(wait)

    user = None
    if len(identifier) <= 100 and len(password) <= PASSWORD_MAX:
        user = NguoiDung.query.filter(
            or_(NguoiDung.ten_dang_nhap == identifier, func.lower(NguoiDung.email) == identifier.lower())
        ).first()
    # Luôn băm/so sánh một lần, kể cả khi không có người dùng, để thời gian không đổi.
    hash_value = user.mat_khau_bam if user is not None else _get_dummy_hash()
    password_ok = check_password_hash(hash_value, password if len(password) <= PASSWORD_MAX else "")
    if user is None or not password_ok or not user.dang_hoat_dong:
        sec.login_limiter.hit(user_key)
        sec.ip_limiter.hit(ip)
        return error(LOGIN_FAILED_MESSAGE, 401)

    sec.login_limiter.reset(user_key)
    user.dang_nhap_lan_cuoi = _now()
    db.session.commit()
    token = create_access_token(identity=str(user.ma_nguoi_dung))
    resp, status = success(_user_dict(user))
    set_access_cookies(resp, token)
    return resp, status


@bp.post("/forgot-password")
def forgot_password():
    """Không gửi email: ghi một yêu cầu để quản trị viên đặt lại mật khẩu. Luôn trả cùng một câu trả lời."""
    payload = request.get_json(silent=True) or {}
    identifier = str(payload.get("identifier") or payload.get("email") or payload.get("ten_dang_nhap") or "").strip()
    if not identifier or len(identifier) > 100:
        return error("Nhập tên đăng nhập hoặc email", 400)
    wait = _request_rate_limited(identifier.lower())
    if wait:
        return _too_many(wait)
    user = NguoiDung.query.filter(
        or_(func.lower(NguoiDung.ten_dang_nhap) == identifier.lower(), func.lower(NguoiDung.email) == identifier.lower())
    ).first()
    if user is not None and user.dang_hoat_dong:
        pending = TokenXacThuc.query.filter_by(ma_nguoi_dung=user.ma_nguoi_dung, loai=REQUEST_KIND, da_dung_luc=None).first()
        if pending is None:
            db.session.add(TokenXacThuc(ma_nguoi_dung=user.ma_nguoi_dung, loai=REQUEST_KIND,
                                        token_bam=_hash_token(secrets.token_urlsafe(32)), het_han=_now() + REQUEST_TTL))
            db.session.commit()
    return success(FORGOT_REQUEST_MESSAGE)


@bp.post("/logout")
def logout():
    resp, status = success("ok")
    unset_jwt_cookies(resp)
    return resp, status


@bp.get("/me")
@login_required
def me():
    return success(_user_dict(current_user()))


@bp.post("/change-password")
@login_required
def change_password():
    sec = get_security()
    user = current_user()
    key = f"pw|{user.ma_nguoi_dung}|{sec.client_ip()}"
    wait = sec.login_limiter.retry_after(key)
    if wait:
        return _too_many(wait)

    payload = request.get_json(silent=True) or {}
    old_password = payload.get("old_password")
    new_password = payload.get("new_password")
    if not isinstance(old_password, str) or not old_password or not isinstance(new_password, str) or not new_password:
        return error("Cần old_password và new_password", 400)
    if not validate_password(new_password, username=user.ten_dang_nhap):
        return error(f"Mật khẩu mới phải có {PASSWORD_MIN}-{PASSWORD_MAX} ký tự, {PASSWORD_RULE_MESSAGE}", 400)
    if len(old_password) > PASSWORD_MAX or not check_password_hash(user.mat_khau_bam, old_password):
        sec.login_limiter.hit(key)
        return error("Mật khẩu cũ không đúng", 400)
    if new_password == old_password:
        return error("Mật khẩu mới phải khác mật khẩu cũ", 400)

    user.mat_khau_bam = generate_password_hash(new_password)
    user.ngay_cap_nhat = _now()
    db.session.commit()
    sec.login_limiter.reset(key)
    return success("ok")
