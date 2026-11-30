"""Xác thực email khi đăng ký + quên/đặt lại mật khẩu. SQLite trong bộ nhớ; việc gửi mail được giả lập."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.extensions import db
from app.models import NguoiDung, TokenXacThuc
from app.routes import auth as auth_routes
from tests_auth.helpers import CSRF, AuthTestCase, add_user, login, rand_pw


class Mailbox:
    """Thu các token mà server định gửi qua email (không có mạng, không có khóa API)."""

    def __init__(self):
        self.verify, self.reset = [], []

    def __enter__(self):
        self._patches = [
            mock.patch("app.mailer.send_verification_email", side_effect=lambda to, tok: self.verify.append((to, tok))),
            mock.patch("app.mailer.send_password_reset_email", side_effect=lambda to, tok: self.reset.append((to, tok))),
        ]
        for patcher in self._patches:
            patcher.start()
        return self

    def __exit__(self, *exc):
        for patcher in self._patches:
            patcher.stop()


def post(client, path, **payload):
    return client.post(f"/api/auth/{path}", json=payload, headers=CSRF)


def register(client, username="bob", email="bob@example.test", password=None):
    password = password or rand_pw()
    r = post(client, "register", ten_dang_nhap=username, email=email, password=password)
    return r, password


class RegisterVerifyTests(AuthTestCase):
    def test_register_sends_token_and_blocks_login_until_verified(self):
        with Mailbox() as mail:
            r, pw = register(self.client)
            self.assertEqual(r.status_code, 201)
            self.assertFalse(r.get_json()["data"]["email_da_xac_thuc"])
            self.assertEqual(len(mail.verify), 1)
            self.assertEqual(mail.verify[0][0], "bob@example.test")

            blocked = login(self.client, "bob", pw)
            self.assertEqual(blocked.status_code, 403)
            self.assertIn("chưa được xác thực", blocked.get_json()["error"])
            self.assertNotIn("Set-Cookie", blocked.headers)

            ok = post(self.client, "verify-email", token=mail.verify[0][1])
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(login(self.client, "bob", pw).status_code, 200)

    def test_token_is_single_use_and_only_hash_is_stored(self):
        with Mailbox() as mail:
            register(self.client)
            token = mail.verify[0][1]
        with self.app.app_context():
            rows = TokenXacThuc.query.all()
            self.assertEqual(len(rows), 1)
            self.assertNotEqual(rows[0].token_bam, token)
            self.assertEqual(len(rows[0].token_bam), 64)
        self.assertEqual(post(self.client, "verify-email", token=token).status_code, 200)
        self.assertEqual(post(self.client, "verify-email", token=token).status_code, 400)

    def test_expired_and_garbage_tokens_are_rejected(self):
        with Mailbox() as mail:
            register(self.client)
            token = mail.verify[0][1]
        with self.app.app_context():
            row = TokenXacThuc.query.one()
            row.het_han = datetime.now(timezone.utc) - timedelta(minutes=1)
            db.session.commit()
        self.assertEqual(post(self.client, "verify-email", token=token).status_code, 400)
        for bad in ("", "x", None, 123, "a" * 500):
            self.assertEqual(post(self.client, "verify-email", token=bad).status_code, 400)

    def test_wrong_password_on_unverified_account_is_still_generic_401(self):
        with Mailbox():
            register(self.client)
        r = login(self.client, "bob", rand_pw())
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "Sai tên đăng nhập hoặc mật khẩu")

    def test_resend_is_generic_and_only_sends_for_unverified_accounts(self):
        add_user(self.app, "carol", rand_pw(), email="carol@example.test", verified=True)
        with Mailbox() as mail:
            register(self.client)
            self.assertEqual(len(mail.verify), 1)
            for email in ("bob@example.test", "carol@example.test", "nobody@example.test", "not-an-email"):
                r = post(self.client, "resend-verification", email=email)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.get_json()["data"], auth_routes.MAIL_REQUEST_MESSAGE)
            self.assertEqual([to for to, _ in mail.verify], ["bob@example.test", "bob@example.test"])
            # Token cũ bị vô hiệu khi gửi lại: chỉ token mới nhất dùng được.
            old, new = mail.verify[0][1], mail.verify[1][1]
            self.assertEqual(post(self.client, "verify-email", token=old).status_code, 400)
            self.assertEqual(post(self.client, "verify-email", token=new).status_code, 200)

    def test_switch_off_creates_verified_accounts_and_skips_check(self):
        with mock.patch.dict(os.environ, {"AUTH_REQUIRE_EMAIL_VERIFICATION": "false"}), Mailbox() as mail:
            r, pw = register(self.client)
            self.assertEqual(r.status_code, 201)
            self.assertEqual(mail.verify, [])
            self.assertEqual(login(self.client, "bob", pw).status_code, 200)

    def test_new_endpoints_need_csrf_header(self):
        for path, body in (("verify-email", {"token": "x" * 20}), ("forgot-password", {"email": "a@b.test"}),
                           ("resend-verification", {"email": "a@b.test"}),
                           ("reset-password", {"token": "x" * 20, "password": rand_pw()})):
            self.assertEqual(self.client.post(f"/api/auth/{path}", json=body).status_code, 403, path)


class PasswordResetTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        add_user(self.app, "dave", self.pw, email="dave@example.test")

    def test_forgot_is_generic_for_unknown_and_sends_for_existing(self):
        with Mailbox() as mail:
            known = post(self.client, "forgot-password", email="Dave@Example.test")
            unknown = post(self.client, "forgot-password", email="ghost@example.test")
            self.assertEqual(known.status_code, 200)
            self.assertEqual(known.get_json(), unknown.get_json())
            self.assertEqual([to for to, _ in mail.reset], ["dave@example.test"])

    def test_reset_changes_password_once_and_old_password_stops_working(self):
        with Mailbox() as mail:
            post(self.client, "forgot-password", email="dave@example.test")
            token = mail.reset[0][1]
        new_pw = rand_pw()
        self.assertEqual(post(self.client, "reset-password", token=token, password=new_pw).status_code, 200)
        self.assertEqual(login(self.client, "dave", self.pw).status_code, 401)
        self.assertEqual(login(self.client, "dave", new_pw).status_code, 200)
        self.assertEqual(post(self.client, "reset-password", token=token, password=rand_pw()).status_code, 400)

    def test_reset_rejects_weak_password_without_burning_the_token(self):
        with Mailbox() as mail:
            post(self.client, "forgot-password", email="dave@example.test")
            token = mail.reset[0][1]
        self.assertEqual(post(self.client, "reset-password", token=token, password="short").status_code, 400)
        self.assertEqual(post(self.client, "reset-password", token=token, password=rand_pw()).status_code, 200)

    def test_new_request_invalidates_previous_reset_token(self):
        with Mailbox() as mail:
            post(self.client, "forgot-password", email="dave@example.test")
            post(self.client, "forgot-password", email="dave@example.test")
            old, new = mail.reset[0][1], mail.reset[1][1]
        self.assertEqual(post(self.client, "reset-password", token=old, password=rand_pw()).status_code, 400)
        self.assertEqual(post(self.client, "reset-password", token=new, password=rand_pw()).status_code, 200)

    def test_expired_reset_token_is_rejected(self):
        with Mailbox() as mail:
            post(self.client, "forgot-password", email="dave@example.test")
            token = mail.reset[0][1]
        with self.app.app_context():
            row = TokenXacThuc.query.one()
            row.het_han = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.session.commit()
        self.assertEqual(post(self.client, "reset-password", token=token, password=rand_pw()).status_code, 400)

    def test_a_verify_token_cannot_be_used_to_reset_a_password(self):
        with Mailbox() as mail:
            register(self.client)
            token = mail.verify[0][1]
        self.assertEqual(post(self.client, "reset-password", token=token, password=rand_pw()).status_code, 400)

    def test_reset_marks_email_verified_so_unverified_user_can_log_in(self):
        with Mailbox() as mail:
            register(self.client, username="erin", email="erin@example.test")
            post(self.client, "forgot-password", email="erin@example.test")
            token = mail.reset[0][1]
        new_pw = rand_pw()
        self.assertEqual(post(self.client, "reset-password", token=token, password=new_pw).status_code, 200)
        self.assertEqual(login(self.client, "erin", new_pw).status_code, 200)

    def test_forgot_password_is_rate_limited_per_address(self):
        with Mailbox():
            codes = [post(self.client, "forgot-password", email="dave@example.test").status_code for _ in range(7)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertIn(429, codes[5:])

    def test_inactive_user_gets_no_mail(self):
        add_user(self.app, "frank", rand_pw(), email="frank@example.test", active=False)
        with Mailbox() as mail:
            r = post(self.client, "forgot-password", email="frank@example.test")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mail.reset, [])


class AdminCreatedAccountTests(AuthTestCase):
    def test_admin_created_user_is_verified_and_can_log_in(self):
        admin_pw = rand_pw()
        add_user(self.app, "root", admin_pw, role="admin")
        self.assertEqual(login(self.client, "root", admin_pw).status_code, 200)
        user_pw = rand_pw()
        r = self.client.post("/api/admin/users", headers=CSRF, json={
            "ten_dang_nhap": "gina", "email": "gina@example.test", "password": user_pw, "vai_tro": "user"})
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.get_json()["data"]["email_da_xac_thuc"])
        other = self.app.test_client()
        self.assertEqual(login(other, "gina", user_pw).status_code, 200)


if __name__ == "__main__":
    unittest.main()
