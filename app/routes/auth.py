import hashlib
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, request
from flask_jwt_extended import create_access_token, set_access_cookies, unset_jwt_cookies
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app import mailer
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
EMAIL_NOT_VERIFIED_MESSAGE = "Email chưa được xác thực. Hãy kiểm tra hộp thư hoặc gửi lại email xác thực."
TOKEN_INVALID_MESSAGE = "Liên kết không hợp lệ hoặc đã hết hạn"
MAIL_REQUEST_MESSAGE = "Nếu email hợp lệ, chúng tôi đã gửi hướng dẫn tới hộp thư của bạn."
VERIFY_TTL = timedelta(hours=24)
RESET_TTL = timedelta(minutes=30)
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


def _verification_required():
    """Công tắc an toàn: AUTH_REQUIRE_EMAIL_VERIFICATION=false tắt bắt buộc xác thực email (mặc định bật)."""
    return os.getenv("AUTH_REQUIRE_EMAIL_VERIFICATION", "true").strip().lower() not in ("0", "false", "no", "off")


def _hash_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_utc(value):
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _issue_token(user, kind, ttl):
    """Tạo token mới và vô hiệu các token cùng loại chưa dùng của người dùng. Trả token gốc (chỉ gửi qua email)."""
    now = _now()
    TokenXacThuc.query.filter_by(ma_nguoi_dung=user.ma_nguoi_dung, loai=kind, da_dung_luc=None).update(
        {"da_dung_luc": now})
    raw = secrets.token_urlsafe(32)
    db.session.add(TokenXacThuc(ma_nguoi_dung=user.ma_nguoi_dung, loai=kind, token_bam=_hash_token(raw),
                                het_han=now + ttl))
    db.session.commit()
    return raw


def _consume_token(raw, kind):
    """Trả (hàng token, người dùng) nếu token hợp lệ, chưa dùng, chưa hết hạn và đánh dấu đã dùng; ngược lại None."""
    if not isinstance(raw, str) or not (16 <= len(raw) <= 200):
        return None
    row = TokenXacThuc.query.filter_by(token_bam=_hash_token(raw), loai=kind).first()
    if row is None or row.da_dung_luc is not None or _as_utc(row.het_han) <= _now():
        return None
    user = db.session.get(NguoiDung, row.ma_nguoi_dung)
    if user is None or not user.dang_hoat_dong:
        return None
    row.da_dung_luc = _now()
    return row, user


def _dispatch(fn, *args):
    """Gửi mail ngoài luồng request để thời gian phản hồi không lộ việc email có tồn tại hay không."""
    if current_app.config.get("TESTING"):
        fn(*args)
        return
    threading.Thread(target=fn, args=args, daemon=True).start()


def _mail_rate_limited(email):
    sec = get_security()
    ip = sec.client_ip()
    keys = (f"mail-ip|{ip}", f"mail-addr|{email}")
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


def _create_user(data, role, verified=False):
    """Tạo người dùng; trả (user, None) hoặc (None, True) nếu trùng tên đăng nhập/email.

    verified=True dành cho tài khoản do quản trị viên tạo (email do admin nhập, không cần liên kết xác thực)."""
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
    require = _verification_required()
    user, duplicate = _create_user(data, role, verified=not require)
    if duplicate:
        return error(DUPLICATE_MESSAGE, 409)
    if require:
        _dispatch(mailer.send_verification_email, user.email, _issue_token(user, "verify_email", VERIFY_TTL))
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
    if _verification_required() and not user.email_da_xac_thuc:
        # Mật khẩu đúng nhưng email chưa xác thực: không đặt cookie, không coi là lần thử sai.
        return error(EMAIL_NOT_VERIFIED_MESSAGE, 403)
    user.dang_nhap_lan_cuoi = _now()
    db.session.commit()
    token = create_access_token(identity=str(user.ma_nguoi_dung))
    resp, status = success(_user_dict(user))
    set_access_cookies(resp, token)
    return resp, status


@bp.post("/verify-email")
def verify_email():
    payload = request.get_json(silent=True) or {}
    consumed = _consume_token(payload.get("token"), "verify_email")
    if consumed is None:
        db.session.rollback()
        return error(TOKEN_INVALID_MESSAGE, 400)
    _, user = consumed
    user.email_da_xac_thuc = True
    db.session.commit()
    return success("ok")


@bp.post("/resend-verification")
def resend_verification():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email") or "").strip().lower()
    if not validate_email(email):
        return success(MAIL_REQUEST_MESSAGE)
    wait = _mail_rate_limited(email)
    if wait:
        return _too_many(wait)
    user = NguoiDung.query.filter(func.lower(NguoiDung.email) == email).first()
    if user is not None and user.dang_hoat_dong and not user.email_da_xac_thuc:
        _dispatch(mailer.send_verification_email, user.email, _issue_token(user, "verify_email", VERIFY_TTL))
    return success(MAIL_REQUEST_MESSAGE)


@bp.post("/forgot-password")
def forgot_password():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email") or "").strip().lower()
    if not validate_email(email):
        return success(MAIL_REQUEST_MESSAGE)
    wait = _mail_rate_limited(email)
    if wait:
        return _too_many(wait)
    user = NguoiDung.query.filter(func.lower(NguoiDung.email) == email).first()
    if user is not None and user.dang_hoat_dong:
        _dispatch(mailer.send_password_reset_email, user.email, _issue_token(user, "reset_password", RESET_TTL))
    return success(MAIL_REQUEST_MESSAGE)


@bp.post("/reset-password")
def reset_password():
    sec = get_security()
    key = f"reset|{sec.client_ip()}"
    wait = sec.login_limiter.retry_after(key)
    if wait:
        return _too_many(wait)
    payload = request.get_json(silent=True) or {}
    new_password = payload.get("password")
    if not validate_password(new_password, username="admin"):  # kiểm tra độ dài trước, chưa biết tài khoản
        return error(f"Mật khẩu phải có {PASSWORD_MIN}-{PASSWORD_MAX} ký tự", 400)
    consumed = _consume_token(payload.get("token"), "reset_password")
    if consumed is None:
        db.session.rollback()
        sec.login_limiter.hit(key)
        return error(TOKEN_INVALID_MESSAGE, 400)
    _, user = consumed
    if not validate_password(new_password, username=user.ten_dang_nhap):
        db.session.rollback()  # trả lại token, người dùng thử lại được
        return error(f"Mật khẩu phải có {PASSWORD_MIN}-{PASSWORD_MAX} ký tự, {PASSWORD_RULE_MESSAGE}", 400)
    user.mat_khau_bam = generate_password_hash(new_password)
    user.email_da_xac_thuc = True  # đã nhận được email nên chứng minh được quyền sở hữu hộp thư
    TokenXacThuc.query.filter_by(ma_nguoi_dung=user.ma_nguoi_dung, loai="reset_password", da_dung_luc=None).update(
        {"da_dung_luc": _now()})
    db.session.commit()
    sec.login_limiter.reset(key)
    return success("ok")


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
