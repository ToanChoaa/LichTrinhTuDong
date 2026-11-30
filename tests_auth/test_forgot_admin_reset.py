from app.extensions import db
from app.models import NguoiDung, TokenXacThuc
from tests_auth.helpers import CSRF, AuthTestCase, add_user, login, rand_pw


def post(client, path, **payload):
    return client.post(path, json=payload, headers=CSRF)


class RegisterWithoutEmailVerification(AuthTestCase):
    def test_register_only_checks_the_email_format_and_can_log_in_straight_away(self):
        pw = rand_pw()
        r = post(self.client, "/api/auth/register", ten_dang_nhap="newbie", email="newbie@example.test", password=pw)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(login(self.client, "newbie", pw).status_code, 200)

    def test_bad_email_format_is_rejected(self):
        r = post(self.client, "/api/auth/register", ten_dang_nhap="newbie", email="not-an-email", password=rand_pw())
        self.assertEqual(r.status_code, 400)

    def test_verification_and_token_reset_routes_are_gone(self):
        rules = {rule.rule for rule in self.app.url_map.iter_rules()}
        for path in ("verify-email", "resend-verification", "reset-password"):
            self.assertNotIn(f"/api/auth/{path}", rules)


class ForgotPasswordGoesToAdmin(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.old = rand_pw()
        add_user(self.app, "dave", self.old, email="dave@example.test")
        self.admin_pw = rand_pw()
        add_user(self.app, "boss", self.admin_pw, role="admin")

    def _admin(self):
        c = self.app.test_client()
        self.assertEqual(login(c, "boss", self.admin_pw).status_code, 200)
        return c

    def test_same_answer_for_known_and_unknown_accounts_and_one_pending_request(self):
        a = post(self.client, "/api/auth/forgot-password", identifier="dave")
        b = post(self.client, "/api/auth/forgot-password", identifier="ghost")
        self.assertEqual((a.status_code, b.status_code), (200, 200))
        self.assertEqual(a.get_json(), b.get_json())
        post(self.client, "/api/auth/forgot-password", identifier="dave@example.test")  # same account by e-mail
        with self.app.app_context():
            self.assertEqual(TokenXacThuc.query.filter_by(loai="forgot_request", da_dung_luc=None).count(), 1)

    def test_admin_sees_the_request_and_resets_to_123456_which_closes_it(self):
        post(self.client, "/api/auth/forgot-password", identifier="dave")
        admin = self._admin()
        pending = admin.get("/api/admin/password-requests").get_json()["data"]
        self.assertEqual([p["ten_dang_nhap"] for p in pending], ["dave"])

        uid = pending[0]["ma_nguoi_dung"]
        r = admin.post(f"/api/admin/users/{uid}/reset-password", headers=CSRF)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["data"]["password"], "123456")
        self.assertEqual(admin.get("/api/admin/password-requests").get_json()["data"], [])
        self.assertEqual(login(self.client, "dave", self.old).status_code, 401)
        self.assertEqual(login(self.client, "dave", "123456").status_code, 200)

    def test_only_admins_can_list_or_reset(self):
        user = self.app.test_client()
        self.assertEqual(login(user, "dave", self.old).status_code, 200)
        self.assertEqual(user.get("/api/admin/password-requests").status_code, 403)
        self.assertEqual(user.post("/api/admin/users/1/reset-password", headers=CSRF).status_code, 403)
        self.assertEqual(self.client.get("/api/admin/password-requests").status_code, 401)

    def test_after_a_reset_the_user_still_needs_a_strong_new_password(self):
        admin = self._admin()
        with self.app.app_context():
            uid = NguoiDung.query.filter_by(ten_dang_nhap="dave").one().ma_nguoi_dung
        admin.post(f"/api/admin/users/{uid}/reset-password", headers=CSRF)
        c = self.app.test_client()
        self.assertEqual(login(c, "dave", "123456").status_code, 200)
        weak = c.post("/api/auth/change-password", json={"old_password": "123456", "new_password": "abcdef12"}, headers=CSRF)
        self.assertEqual(weak.status_code, 400)
        ok = c.post("/api/auth/change-password", json={"old_password": "123456", "new_password": rand_pw()}, headers=CSRF)
        self.assertEqual(ok.status_code, 200)

    def test_reset_unknown_user_is_404(self):
        self.assertEqual(self._admin().post("/api/admin/users/9999/reset-password", headers=CSRF).status_code, 404)
