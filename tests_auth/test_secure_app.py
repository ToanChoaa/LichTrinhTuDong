"""Kiểm tra secure_app (App B được bọc). KHÔNG chạm CSDL: mọi request bị chặn trước khi tới view.

Import secure_app nạp stocktrain_e02.config (và .env của pipeline) TRONG TIẾN TRÌNH, giống pipeline;
tệp .env không được đọc hay in bởi test. Nếu thiếu cấu hình CSDL thì test bị bỏ qua và nêu lý do.
"""
import os
import secrets
import unittest

os.environ.setdefault("JWT_SECRET_KEY", secrets.token_urlsafe(48))

try:
    import secure_app
except RuntimeError as exc:  # db_kwargs() thiếu DB_PASSWORD
    secure_app = None
    SKIP_REASON = f"secure_app không import được: {type(exc).__name__}"
else:
    SKIP_REASON = ""

PROTECTED_GETS = [
    "/api/stocks",
    "/api/prices?symbol=FPT",
    "/api/models",
    "/api/predictions/latest?symbol=FPT",
    "/api/predictions/history?symbol=FPT",
    "/api/volatility/latest?symbol=FPT",
    "/api/volatility/history?symbol=FPT",
    "/api/risk-return/latest?symbol=FPT",
]


@unittest.skipIf(secure_app is None, SKIP_REASON)
class SecureAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = secure_app.application
        cls.client = cls.app.test_client()
        cls.rules = {r.rule: r for r in cls.app.url_map.iter_rules()}

    def test_wraps_the_pipeline_app_object(self):
        from stocktrain_e02.api import app as e02_app
        self.assertIs(self.app, e02_app)
        self.assertIs(secure_app.app, e02_app)

    def test_connects_only_to_expected_database_name(self):
        self.assertEqual(self.app.config["SQLALCHEMY_DATABASE_URI"].database, "klcn284")

    def test_no_co_phieu_blueprints_are_registered_and_cap_nhat_does_not_exist(self):
        self.assertFalse([r for r in self.rules if "cap-nhat" in r])
        self.assertFalse([r for r in self.rules if r.startswith("/api/co-phieu")])
        for prefix in ("stocks.", "analysis.", "training.", "predictions.", "evaluation."):
            self.assertFalse([ep for ep in self.app.view_functions if ep.startswith(prefix)], prefix)
        self.assertIn("/api/auth/login", self.rules)
        self.assertIn("/api/admin/users", self.rules)

    def test_every_e02_e10_route_exists_and_requires_login(self):
        for url in PROTECTED_GETS:
            path = url.split("?")[0]
            with self.subTest(path=path):
                self.assertIn(path, self.rules)
                self.assertEqual(self.client.get(url).status_code, 401)

    def test_writes_without_csrf_header_are_403(self):
        self.assertEqual(self.client.post("/api/stocks").status_code, 403)
        self.assertEqual(self.client.post("/api/auth/login", json={}).status_code, 403)

    def test_health_is_in_public_allowlist(self):
        with self.app.app_context():
            from app.security import get_security
            self.assertTrue(get_security().is_public("/api/health"))
            self.assertFalse(get_security().is_public("/api/stocks"))

    def test_preflight_is_not_blocked_by_the_guard(self):
        self.assertNotIn(self.client.options("/api/stocks").status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
