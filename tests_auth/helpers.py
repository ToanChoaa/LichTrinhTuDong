"""Tiện ích test xác thực. NGHIÊM CẤM kết nối klcn284: dùng SQLite trong bộ nhớ, chỉ 2 bảng.

Khóa/mật khẩu trong test được sinh ngẫu nhiên lúc chạy, không viết cứng.
Chạy từ thư mục gốc:  python -m unittest discover -s tests_auth -t . -v
"""
import secrets
import unittest

from flask import Flask
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import NguoiDung, TokenXacThuc, VaiTro
from app.routes.admin import bp as admin_bp
from app.routes.auth import bp as auth_bp
from app.routes.performance import bp as performance_bp
from app.routes.common import admin_required, current_user_id, login_required
from app.security import SecuritySettings, init_security

CSRF = {"X-Requested-With": "StockTrain"}


def rand_pw():
    return "Pw-9" + secrets.token_urlsafe(12)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_app(clock=None, **settings_overrides):
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", TESTING=True)
    settings = SecuritySettings(jwt_secret=secrets.token_urlsafe(48), **settings_overrides)
    init_security(app, settings, clock=clock or FakeClock())
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(performance_bp)

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    @app.post("/api/echo")
    def echo():
        return {"ok": True}

    @app.get("/api/admin-only")
    @admin_required
    def admin_only():
        return {"ok": True}

    @app.get("/api/who")
    @login_required
    def who():
        return {"id": current_user_id()}

    @app.route("/api/webhook/zalo/event", methods=["GET", "POST"])
    def webhook():
        return {"ok": True}

    @app.get("/api/health")
    def health():
        return {"ok": True}

    with app.app_context():
        db.metadata.create_all(bind=db.engine, tables=[VaiTro.__table__, NguoiDung.__table__, TokenXacThuc.__table__])
        # Minimal stand-in for the only table that references nguoi_dung (delete checks it); SQLite does not enforce the FK.
        db.session.execute(text('CREATE TABLE cuoc_hoi_thoai_chatbot (ma_hoi_thoai INTEGER PRIMARY KEY, '
                                'ma_nguoi_dung INTEGER, ma_zalo VARCHAR(50), kenh VARCHAR(20), bat_dau_luc TIMESTAMP, ket_thuc_luc TIMESTAMP)'))
        db.session.add_all([VaiTro(ky_hieu="admin", ten_vai_tro="Quản trị viên"),
                            VaiTro(ky_hieu="user", ten_vai_tro="Người dùng")])
        db.session.commit()
    return app


def add_user(app, username, password, role="user", active=True, email=None, verified=True):
    with app.app_context():
        role_row = VaiTro.query.filter_by(ky_hieu=role).one()
        user = NguoiDung(
            ten_dang_nhap=username,
            email=email or f"{username}@example.test",
            mat_khau_bam=generate_password_hash(password),
            ma_vai_tro=role_row.ma_vai_tro,
            dang_hoat_dong=active,
            email_da_xac_thuc=verified,
        )
        db.session.add(user)
        db.session.commit()
        return user.ma_nguoi_dung


def login(client, username, password, headers=None, ip=None):
    kwargs = {"json": {"ten_dang_nhap": username, "password": password}, "headers": dict(CSRF, **(headers or {}))}
    if ip:
        kwargs["environ_overrides"] = {"REMOTE_ADDR": "127.0.0.1"}
        kwargs["headers"]["X-Forwarded-For"] = ip
    return client.post("/api/auth/login", **kwargs)


class AuthTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.app = make_app(self.clock)
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def user_row(self, username):
        with self.app.app_context():
            return NguoiDung.query.filter_by(ten_dang_nhap=username).one()
