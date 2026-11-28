import secrets
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import jwt as pyjwt
from flask_jwt_extended import create_access_token

from app.extensions import db
from app.models import NguoiDung
from tests_auth.helpers import CSRF, AuthTestCase, add_user, login, rand_pw

GENERIC = "Sai tên đăng nhập hoặc mật khẩu"


class LoginTests(AuthTestCase):
    def test_login_ok_sets_httponly_lax_cookie_and_no_token_in_body(self):
        pw = rand_pw()
        add_user(self.app, "alice", pw)
        r = login(self.client, "alice", pw)
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertNotIn("access_token", str(body))
        self.assertEqual(body["data"]["vai_tro"], "user")
        cookie = r.headers.get("Set-Cookie")
        self.assertIn("access_token_cookie=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)  # AUTH_COOKIE_SECURE tắt mặc định
        self.assertIsNotNone(self.user_row("alice").dang_nhap_lan_cuoi)

    def test_login_by_email(self):
        pw = rand_pw()
        add_user(self.app, "bob", pw, email="Bob@Example.test")
        self.assertEqual(login(self.client, "bob@example.TEST", pw).status_code, 200)

    def test_wrong_password_unknown_user_and_disabled_share_one_generic_error(self):
        pw = rand_pw()
        add_user(self.app, "carol", pw)
        add_user(self.app, "dave", pw, active=False)
        responses = [
            login(self.client, "carol", rand_pw()),
            login(self.client, "nobody", pw),
            login(self.client, "dave", pw),  # đúng mật khẩu nhưng bị vô hiệu hóa
        ]
        for r in responses:
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.get_json(), {"data": None, "error": GENERIC})

    def test_unknown_user_still_runs_one_hash_comparison(self):
        with mock.patch("app.routes.auth.check_password_hash", return_value=False) as chk:
            login(self.client, "ghost", rand_pw())
        self.assertEqual(chk.call_count, 1)

    def test_login_requires_csrf_header(self):
        pw = rand_pw()
        add_user(self.app, "erin", pw)
        r = self.client.post("/api/auth/login", json={"ten_dang_nhap": "erin", "password": pw})
        self.assertEqual(r.status_code, 403)

    def test_missing_fields(self):
        r = self.client.post("/api/auth/login", json={}, headers=CSRF)
        self.assertEqual(r.status_code, 400)


class TokenTests(AuthTestCase):
    def _set_token(self, token):
        self.client.set_cookie("access_token_cookie", token)

    def test_me_without_cookie_is_401(self):
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_me_after_login(self):
        pw = rand_pw()
        add_user(self.app, "frank", pw)
        login(self.client, "frank", pw)
        r = self.client.get("/api/auth/me")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["data"]["ten_dang_nhap"], "frank")

    def test_expired_token_is_401(self):
        uid = add_user(self.app, "gina", rand_pw())
        with self.app.app_context():
            token = create_access_token(identity=str(uid), expires_delta=timedelta(seconds=-5))
        self._set_token(token)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_bad_signature_is_401_not_422(self):
        uid = add_user(self.app, "hank", rand_pw())
        forged = pyjwt.encode(
            {"sub": str(uid), "type": "access", "fresh": False, "jti": "x", "iat": 1,
             "exp": int(datetime.now(timezone.utc).timestamp()) + 600},
            secrets.token_urlsafe(48), algorithm="HS256")
        self._set_token(forged)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_garbage_token_is_401(self):
        self._set_token("not-a-jwt")
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_disabling_user_invalidates_existing_session_immediately(self):
        pw = rand_pw()
        uid = add_user(self.app, "ivy", pw)
        login(self.client, "ivy", pw)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)
        with self.app.app_context():
            db.session.get(NguoiDung, uid).dang_hoat_dong = False
            db.session.commit()
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_logout_clears_cookie_and_requires_csrf(self):
        pw = rand_pw()
        add_user(self.app, "jack", pw)
        login(self.client, "jack", pw)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 403)  # thiếu CSRF bị từ chối
        r = self.client.post("/api/auth/logout", headers=CSRF)
        self.assertEqual(r.status_code, 200)
        self.assertIn("access_token_cookie=;", r.headers.get("Set-Cookie"))
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_logout_works_without_valid_session(self):
        self.assertEqual(self.client.post("/api/auth/logout", headers=CSRF).status_code, 200)


class PermissionTests(AuthTestCase):
    def test_user_is_403_on_admin_routes_and_unauthenticated_is_401(self):
        pw = rand_pw()
        add_user(self.app, "kate", pw)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 401)
        login(self.client, "kate", pw)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/api/admin-only").status_code, 403)

    def test_admin_can_list_users_and_reach_admin_route(self):
        pw = rand_pw()
        add_user(self.app, "root1", pw, role="admin")
        login(self.client, "root1", pw)
        r = self.client.get("/api/admin/users")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["data"]), 1)
        self.assertEqual(self.client.get("/api/admin-only").status_code, 200)

    def test_current_user_id_comes_from_session(self):
        pw = rand_pw()
        uid = add_user(self.app, "liam", pw)
        login(self.client, "liam", pw)
        self.assertEqual(self.client.get("/api/who").get_json(), {"id": uid})


class RegisterTests(AuthTestCase):
    def reg(self, **over):
        body = {"ten_dang_nhap": "newuser", "email": "new@example.test", "password": rand_pw()}
        body.update(over)
        return self.client.post("/api/auth/register", json=body, headers=CSRF)

    def test_role_is_always_user_even_if_client_sends_admin(self):
        r = self.reg(vai_tro="admin", ma_vai_tro=1, role="admin", ky_hieu="admin")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["data"]["vai_tro"], "user")

    def test_register_does_not_log_in(self):
        r = self.reg()
        self.assertNotIn("Set-Cookie", r.headers)

    def test_duplicates_return_same_generic_error_case_insensitive(self):
        self.assertEqual(self.reg().status_code, 201)
        by_name = self.reg(ten_dang_nhap="NEWUSER", email="other@example.test")
        by_mail = self.reg(ten_dang_nhap="another", email="NEW@example.test")
        self.assertEqual(by_name.status_code, 409)
        self.assertEqual(by_mail.status_code, 409)
        self.assertEqual(by_name.get_json(), by_mail.get_json())

    def test_validation(self):
        def fresh(**kw):  # mỗi lần qua cửa sổ rate limit để chỉ kiểm tra việc xác thực đầu vào
            self.clock.advance(3601)
            return self.reg(**kw).status_code

        self.assertEqual(fresh(password="short"), 400)
        self.assertEqual(fresh(ten_dang_nhap="a b"), 400)
        self.assertEqual(fresh(ten_dang_nhap="ab"), 400)
        self.assertEqual(fresh(email="not-an-email"), 400)
        self.assertEqual(fresh(email="a" * 96 + "@x.io"), 400)  # 101 ký tự > 100
        self.assertEqual(fresh(password="x" * 129), 400)

    def test_register_requires_csrf_header(self):
        r = self.client.post("/api/auth/register", json={"ten_dang_nhap": "zed", "email": "z@example.test",
                                                         "password": rand_pw()})
        self.assertEqual(r.status_code, 403)

    def test_register_rate_limited_per_ip(self):
        codes = [self.reg(ten_dang_nhap=f"user{i}", email=f"u{i}@example.test").status_code for i in range(6)]
        self.assertEqual(codes[:5], [201] * 5)
        self.assertEqual(codes[5], 429)
        blocked = self.reg(ten_dang_nhap="user9", email="u9@example.test")
        self.assertIn("Retry-After", blocked.headers)
        self.clock.advance(3601)
        self.assertEqual(self.reg(ten_dang_nhap="user10", email="u10@example.test").status_code, 201)


class ChangePasswordTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        self.uid = add_user(self.app, "mona", self.pw)
        login(self.client, "mona", self.pw)

    def change(self, old, new):
        return self.client.post("/api/auth/change-password", json={"old_password": old, "new_password": new},
                                headers=CSRF)

    def test_wrong_old_password(self):
        self.assertEqual(self.change(rand_pw(), rand_pw()).status_code, 400)

    def test_new_must_differ_and_meet_policy(self):
        self.assertEqual(self.change(self.pw, self.pw).status_code, 400)
        self.assertEqual(self.change(self.pw, "short").status_code, 400)

    def test_success_updates_hash_and_ngay_cap_nhat(self):
        with self.app.app_context():
            u = db.session.get(NguoiDung, self.uid)
            u.ngay_cap_nhat = datetime(2000, 1, 1)
            db.session.commit()
        new = rand_pw()
        self.assertEqual(self.change(self.pw, new).status_code, 200)
        with self.app.app_context():
            self.assertGreater(db.session.get(NguoiDung, self.uid).ngay_cap_nhat, datetime(2001, 1, 1))
        fresh = self.app.test_client()
        self.assertEqual(login(fresh, "mona", self.pw).status_code, 401)
        self.assertEqual(login(fresh, "mona", new).status_code, 200)

    def test_requires_login_and_csrf(self):
        anon = self.app.test_client()
        r = anon.post("/api/auth/change-password", json={"old_password": "a", "new_password": "b"}, headers=CSRF)
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/api/auth/change-password", json={"old_password": self.pw, "new_password": rand_pw()})
        self.assertEqual(r.status_code, 403)


class UserManagementTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        self.admin_id = add_user(self.app, "boss", self.pw, role="admin")
        self.user_id = add_user(self.app, "staff", rand_pw())
        login(self.client, "boss", self.pw)

    def patch(self, uid, **body):
        return self.client.patch(f"/api/admin/users/{uid}", json=body, headers=CSRF)

    def test_last_active_admin_cannot_be_demoted_or_disabled(self):
        self.assertEqual(self.patch(self.admin_id, vai_tro="user").status_code, 409)
        self.assertEqual(self.patch(self.admin_id, dang_hoat_dong=False).status_code, 409)
        self.assertTrue(self.user_row("boss").dang_hoat_dong)

    def test_with_second_admin_one_can_step_down_but_not_the_last(self):
        second = add_user(self.app, "boss2", rand_pw(), role="admin")
        self.assertEqual(self.patch(second, vai_tro="user").status_code, 200)
        self.assertEqual(self.patch(self.admin_id, vai_tro="user").status_code, 409)

    def test_inactive_admin_does_not_count_as_a_spare(self):
        add_user(self.app, "boss3", rand_pw(), role="admin", active=False)
        self.assertEqual(self.patch(self.admin_id, dang_hoat_dong=False).status_code, 409)

    def test_admin_can_change_role_and_toggle_active_of_a_user(self):
        r = self.patch(self.user_id, vai_tro="admin")
        self.assertEqual(r.get_json()["data"]["vai_tro"], "admin")
        self.assertEqual(self.patch(self.user_id, dang_hoat_dong=False).get_json()["data"]["dang_hoat_dong"], False)

    def test_patch_validation_and_not_found(self):
        self.assertEqual(self.patch(self.user_id).status_code, 400)
        self.assertEqual(self.patch(self.user_id, vai_tro="root").status_code, 400)
        self.assertEqual(self.patch(self.user_id, dang_hoat_dong="no").status_code, 400)
        self.assertEqual(self.patch(9999, vai_tro="user").status_code, 404)

    def test_admin_creates_user_with_explicit_role(self):
        body = {"ten_dang_nhap": "made", "email": "made@example.test", "password": rand_pw(), "vai_tro": "admin"}
        r = self.client.post("/api/admin/users", json=body, headers=CSRF)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["data"]["vai_tro"], "admin")
        bad = self.client.post("/api/admin/users", json=dict(body, vai_tro="x", ten_dang_nhap="made2"), headers=CSRF)
        self.assertEqual(bad.status_code, 400)

    def test_user_management_denied_to_plain_user(self):
        pw = rand_pw()
        add_user(self.app, "plain", pw)
        c = self.app.test_client()
        login(c, "plain", pw)
        self.assertEqual(c.patch(f"/api/admin/users/{self.user_id}", json={"vai_tro": "admin"},
                                 headers=CSRF).status_code, 403)
        self.assertEqual(c.post("/api/admin/users", json={}, headers=CSRF).status_code, 403)


if __name__ == "__main__":
    unittest.main()
