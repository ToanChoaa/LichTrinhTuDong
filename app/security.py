"""Bảo vệ xác thực dùng chung cho App A (run.py) và secure_app.py (cổng của App B).

Gồm: cấu hình từ biến môi trường, bộ giới hạn thử sai trong bộ nhớ, kiểm tra header CSRF,
allowlist route công khai, lấy IP client đáng tin và `before_request` mặc định bắt đăng nhập.

GIỚI HẠN CỦA RATE LIMIT: dữ liệu nằm trong bộ nhớ của MỘT tiến trình; mất khi khởi động lại và
không chia sẻ giữa nhiều tiến trình/worker. Khi bộ đếm đầy (max_keys) mục cũ nhất bị loại.
"""
from __future__ import annotations

import ipaddress
import os
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import timedelta

from flask import current_app, request

from app.extensions import db, jwt
from app.routes.common import authenticate_request, error

# ── Chính sách đầu vào ─────────────────────────────────────────────────────────
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,50}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EMAIL_MAX = 100
PASSWORD_MIN = 8
PASSWORD_MAX = 128  # chặn băm mật khẩu quá dài (tốn CPU)


def validate_username(value):
    return bool(USERNAME_RE.match(value or ""))


def validate_email(value):
    return bool(value) and len(value) <= EMAIL_MAX and bool(EMAIL_RE.match(value))


# Hai tài khoản có sẵn của nhóm được miễn quy tắc ký tự (chỉ khi đổi/đặt lại mật khẩu của chính họ).
PASSWORD_EXEMPT_USERNAMES = frozenset({"admin", "user"})
PASSWORD_RULE_MESSAGE = "gồm chữ hoa, chữ thường, chữ số và ký tự đặc biệt"


def is_strong_password(value):
    return (
        any(c.islower() for c in value)
        and any(c.isupper() for c in value)
        and any(c.isdigit() for c in value)
        and any(not c.isalnum() and not c.isspace() for c in value)
    )


def validate_password(value, username=None):
    """Độ dài 8-128; trừ tài khoản admin/user, còn lại bắt buộc đủ 4 loại ký tự."""
    if not (isinstance(value, str) and PASSWORD_MIN <= len(value) <= PASSWORD_MAX):
        return False
    if isinstance(username, str) and username.strip().lower() in PASSWORD_EXEMPT_USERNAMES:
        return True
    return is_strong_password(value)


# ── Cấu hình ────────────────────────────────────────────────────────────────────
# Route không cần đăng nhập. /logout công khai để cookie hết hạn vẫn xóa được (vẫn bắt CSRF).
DEFAULT_PUBLIC_PATHS = (
    "/api/health",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
    "/api/auth/verify-email",
    "/api/auth/resend-verification",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


JWT_SECRET_MIN_LENGTH = 32
# The value shipped in .env.auth.example. tests_auth/test_jwt_secret.py checks it still matches that file.
PLACEHOLDER_SECRET = "<dien-khoa-ngau-nhien-32-ky-tu-tro-len>"
JWT_SECRET_MESSAGES = {
    "missing": "JWT_SECRET_KEY chưa được đặt hoặc đang trống. Tạo khóa ngẫu nhiên từ 32 ký tự trở lên và đặt trong .env.auth.",
    "placeholder": "JWT_SECRET_KEY vẫn là chuỗi giữ chỗ của .env.auth.example. Hãy thay bằng khóa ngẫu nhiên từ 32 ký tự trở lên.",
    "short": f"JWT_SECRET_KEY quá ngắn: cần ít nhất {JWT_SECRET_MIN_LENGTH} ký tự.",
}


def jwt_secret_problem(secret):
    """None if the key is acceptable, else 'missing' | 'placeholder' | 'short'. Placeholder is checked before length."""
    value = secret.strip() if isinstance(secret, str) else ""
    if not value:
        return "missing"
    lowered = value.lower()
    if (value == PLACEHOLDER_SECRET or (value.startswith("<") and value.endswith(">"))
            or "dien-khoa-ngau-nhien" in lowered):
        return "placeholder"
    if len(value) < JWT_SECRET_MIN_LENGTH:
        return "short"
    return None


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)
    if value < 1:
        raise RuntimeError(f"{name} phải là số nguyên dương")
    return value


def _env_list(name):
    return tuple(x.strip() for x in os.getenv(name, "").split(",") if x.strip())


@dataclass(frozen=True)
class SecuritySettings:
    jwt_secret: str
    access_minutes: int = 60
    cookie_secure: bool = False
    csrf_header: str = "X-Requested-With"
    csrf_value: str = "StockTrain"
    trusted_proxies: tuple = ("127.0.0.1", "::1")
    login_max_failures: int = 5
    login_window_seconds: int = 900
    ip_max_failures: int = 20
    register_max_per_window: int = 5
    register_window_seconds: int = 3600
    limiter_max_keys: int = 5000
    # Chỉ miễn đăng nhập (vẫn bắt CSRF).
    public_paths: tuple = DEFAULT_PUBLIC_PATHS
    # Miễn cả đăng nhập lẫn CSRF: dành cho webhook tự xác thực bằng khóa riêng (vd. Zalo, thêm sau).
    external_prefixes: tuple = ()

    def __post_init__(self):
        problem = jwt_secret_problem(self.jwt_secret)
        if problem:
            raise RuntimeError(JWT_SECRET_MESSAGES[problem])  # never includes the value

    @classmethod
    def from_env(cls):
        extra_public = _env_list("AUTH_PUBLIC_PATHS_EXTRA")
        external = _env_list("AUTH_EXTERNAL_PREFIXES")
        for item in extra_public + external:
            if not item.startswith("/api/") or item == "/api/":
                raise RuntimeError("AUTH_PUBLIC_PATHS_EXTRA / AUTH_EXTERNAL_PREFIXES phải bắt đầu bằng /api/<...>")
        return cls(
            jwt_secret=os.getenv("JWT_SECRET_KEY", ""),
            access_minutes=_env_int("AUTH_ACCESS_TOKEN_MINUTES", 60),
            cookie_secure=os.getenv("AUTH_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on"),
            csrf_value=os.getenv("AUTH_CSRF_HEADER_VALUE", "StockTrain").strip() or "StockTrain",
            trusted_proxies=_env_list("AUTH_TRUSTED_PROXY_IPS") or ("127.0.0.1", "::1"),
            login_max_failures=_env_int("AUTH_LOGIN_MAX_FAILURES", 5),
            login_window_seconds=_env_int("AUTH_LOGIN_WINDOW_SECONDS", 900),
            ip_max_failures=_env_int("AUTH_IP_MAX_FAILURES", 20),
            register_max_per_window=_env_int("AUTH_REGISTER_MAX_PER_WINDOW", 5),
            register_window_seconds=_env_int("AUTH_REGISTER_WINDOW_SECONDS", 3600),
            public_paths=DEFAULT_PUBLIC_PATHS + extra_public,
            external_prefixes=external,
        )


# ── Bộ giới hạn trong bộ nhớ ─────────────────────────────────────────────────────
class AttemptLimiter:
    """Đếm số lần trong cửa sổ trượt; khóa TẠM THỜI khi đạt ngưỡng; có TTL và giới hạn kích thước."""

    def __init__(self, max_attempts, window_seconds, max_keys=5000, clock=time.monotonic):
        self.max_attempts = max_attempts
        self.window = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._data = OrderedDict()
        self._lock = threading.Lock()
        self._ops = 0

    def _prune_key(self, key, now):
        dq = self._data.get(key)
        if dq is None:
            return None
        while dq and now - dq[0] >= self.window:
            dq.popleft()
        if not dq:
            del self._data[key]
            return None
        return dq

    def _sweep(self, now):
        for key in list(self._data):
            self._prune_key(key, now)

    def retry_after(self, key):
        """0 nếu chưa bị khóa; ngược lại số giây còn lại (>=1)."""
        with self._lock:
            now = self._clock()
            dq = self._prune_key(key, now)
            if dq is not None and len(dq) >= self.max_attempts:
                return max(1, int(dq[0] + self.window - now) + 1)
            return 0

    def hit(self, key):
        with self._lock:
            now = self._clock()
            self._ops += 1
            if self._ops % 256 == 0:
                self._sweep(now)
            dq = self._prune_key(key, now)
            if dq is None:
                dq = deque(maxlen=self.max_attempts)
                self._data[key] = dq
            dq.append(now)
            self._data.move_to_end(key)
            while len(self._data) > self.max_keys:
                self._data.popitem(last=False)

    def reset(self, key):
        with self._lock:
            self._data.pop(key, None)

    def size(self):
        with self._lock:
            self._sweep(self._clock())
            return len(self._data)


class AuthSecurity:
    def __init__(self, settings, clock=time.monotonic):
        self.settings = settings
        s = settings
        self.login_limiter = AttemptLimiter(s.login_max_failures, s.login_window_seconds, s.limiter_max_keys, clock)
        self.ip_limiter = AttemptLimiter(s.ip_max_failures, s.login_window_seconds, s.limiter_max_keys, clock)
        self.register_limiter = AttemptLimiter(s.register_max_per_window, s.register_window_seconds, s.limiter_max_keys, clock)

    def is_external(self, path):
        return any(path.startswith(prefix) for prefix in self.settings.external_prefixes)

    def is_public(self, path):
        return path in self.settings.public_paths

    def client_ip(self):
        """Chỉ tin X-Forwarded-For khi kết nối đến từ proxy tin cậy (Express). Ngược lại dùng remote_addr."""
        remote = request.remote_addr or ""
        if remote in self.settings.trusted_proxies:
            forwarded = request.headers.get("X-Forwarded-For", "")
            candidate = forwarded.split(",")[-1].strip() if forwarded else ""
            if candidate:
                try:
                    return str(ipaddress.ip_address(candidate))
                except ValueError:
                    pass
        return remote or "unknown"


def get_security():
    return current_app.extensions["auth_security"]


# ── Trình xử lý lỗi JWT: luôn 401 (không còn 422) ────────────────────────────────
@jwt.unauthorized_loader
def _jwt_missing(_reason):
    return error("Cần đăng nhập", 401)


@jwt.invalid_token_loader
def _jwt_invalid(_reason):
    return error("Cần đăng nhập", 401)


@jwt.expired_token_loader
def _jwt_expired(_header, _payload):
    return error("Cần đăng nhập", 401)


@jwt.token_verification_failed_loader
def _jwt_verification_failed(_header, _payload):
    return error("Cần đăng nhập", 401)


# ── before_request / after_request ───────────────────────────────────────────────
def _guard():
    sec = get_security()
    if request.method == "OPTIONS":
        return None
    path = request.path
    if sec.is_external(path):
        return None  # webhook tự xác thực bằng khóa riêng
    if request.method not in SAFE_METHODS:
        if request.headers.get(sec.settings.csrf_header) != sec.settings.csrf_value:
            return error("Thiếu hoặc sai header chống CSRF", 403)
    if sec.is_public(path):
        return None
    _, err = authenticate_request()
    return err


def _no_store_for_auth(response):
    if request.path.startswith("/api/auth/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def init_security(app, settings=None, clock=time.monotonic):
    """Cấu hình JWT (cookie HttpOnly), CSDL, giới hạn tốc độ và guard mặc định bắt đăng nhập.

    Gọi MỘT lần cho mỗi đối tượng Flask, sau khi đã đặt SQLALCHEMY_DATABASE_URI.
    """
    settings = settings or SecuritySettings.from_env()
    app.config.update(
        JWT_SECRET_KEY=settings.jwt_secret,
        JWT_TOKEN_LOCATION=["cookies"],
        JWT_ACCESS_TOKEN_EXPIRES=timedelta(minutes=settings.access_minutes),
        JWT_COOKIE_SECURE=settings.cookie_secure,
        JWT_COOKIE_SAMESITE="Lax",
        JWT_COOKIE_CSRF_PROTECT=False,  # tự quản bằng header tùy chỉnh (_guard)
        JWT_SESSION_COOKIE=False,
        JWT_ACCESS_COOKIE_PATH="/",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )
    app.extensions["auth_security"] = AuthSecurity(settings, clock)
    db.init_app(app)
    jwt.init_app(app)
    app.before_request(_guard)
    app.after_request(_no_store_for_auth)
    return app.extensions["auth_security"]
