import secrets
import unittest

from app.security import AttemptLimiter, SecuritySettings
from tests_auth.helpers import CSRF, AuthTestCase, FakeClock, add_user, login, make_app, rand_pw


class LoginRateLimitTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        add_user(self.app, "victim", self.pw)

    def fail(self, n, ip=None, user="victim"):
        return [login(self.client, user, rand_pw(), ip=ip).status_code for _ in range(n)]

    def test_five_failures_lock_temporarily_even_for_correct_password(self):
        self.assertEqual(self.fail(5, ip="203.0.113.5"), [401] * 5)
        r = login(self.client, "victim", self.pw, ip="203.0.113.5")
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r.headers)
        self.assertGreaterEqual(int(r.headers["Retry-After"]), 1)

    def test_lock_is_temporary_not_permanent(self):
        self.fail(5, ip="203.0.113.5")
        self.clock.advance(901)
        self.assertEqual(login(self.client, "victim", self.pw, ip="203.0.113.5").status_code, 200)

    def test_other_ip_is_not_locked_out_by_attacker(self):
        self.fail(5, ip="203.0.113.5")
        self.assertEqual(login(self.client, "victim", self.pw, ip="198.51.100.9").status_code, 200)

    def test_successful_login_resets_the_user_counter(self):
        self.fail(4, ip="203.0.113.5")
        self.assertEqual(login(self.client, "victim", self.pw, ip="203.0.113.5").status_code, 200)
        self.assertEqual(self.fail(4, ip="203.0.113.5"), [401] * 4)

    def test_xff_is_ignored_when_peer_is_not_a_trusted_proxy(self):
        # Kẻ tấn công kết nối trực tiếp (không phải Express) và giả X-Forwarded-For mỗi lần.
        codes = []
        for i in range(6):
            r = self.client.post(
                "/api/auth/login", json={"ten_dang_nhap": "victim", "password": rand_pw()},
                headers=dict(CSRF, **{"X-Forwarded-For": f"10.9.9.{i}"}),
                environ_overrides={"REMOTE_ADDR": "192.0.2.77"})
            codes.append(r.status_code)
        self.assertEqual(codes, [401] * 5 + [429])

    def test_ip_wide_cap_blocks_username_spraying(self):
        app = make_app(self.clock, ip_max_failures=3)
        c = app.test_client()
        add_user(app, "target", self.pw)
        for name in ("u1", "u2", "u3"):
            login(c, name, rand_pw(), ip="203.0.113.50")
        self.assertEqual(login(c, "target", self.pw, ip="203.0.113.50").status_code, 429)

    def test_change_password_wrong_old_is_rate_limited(self):
        login(self.client, "victim", self.pw)
        codes = [self.client.post("/api/auth/change-password",
                                  json={"old_password": rand_pw(), "new_password": rand_pw()},
                                  headers=CSRF).status_code for _ in range(6)]
        self.assertEqual(codes, [400] * 5 + [429])


class LimiterUnitTests(unittest.TestCase):
    def test_ttl_and_size_are_bounded(self):
        clock = FakeClock()
        lim = AttemptLimiter(max_attempts=3, window_seconds=60, max_keys=50, clock=clock)
        for i in range(500):
            lim.hit(f"k{i}")
        self.assertLessEqual(lim.size(), 50)
        clock.advance(61)
        self.assertEqual(lim.size(), 0)  # mục hết hạn được dọn

    def test_blocks_at_threshold_and_expires(self):
        clock = FakeClock()
        lim = AttemptLimiter(3, 60, clock=clock)
        for _ in range(3):
            self.assertEqual(lim.retry_after("a"), 0)
            lim.hit("a")
        self.assertGreater(lim.retry_after("a"), 0)
        lim.reset("a")
        self.assertEqual(lim.retry_after("a"), 0)

    def test_short_secret_is_refused(self):
        with self.assertRaises(RuntimeError):
            SecuritySettings(jwt_secret="short")
        with self.assertRaises(RuntimeError):
            SecuritySettings(jwt_secret="")
        SecuritySettings(jwt_secret=secrets.token_urlsafe(48))  # đủ dài thì hợp lệ


class CsrfAndGuardTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        add_user(self.app, "zoe", self.pw)

    def test_unauthenticated_get_is_401_even_for_existing_routes(self):
        self.assertEqual(self.client.get("/api/ping").status_code, 401)
        self.assertEqual(self.client.get("/api/does-not-exist").status_code, 401)

    def test_health_is_public(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_authenticated_write_without_header_is_403_and_with_header_ok(self):
        login(self.client, "zoe", self.pw)
        self.assertEqual(self.client.post("/api/echo").status_code, 403)
        self.assertEqual(self.client.post("/api/echo", headers={"X-Requested-With": "wrong"}).status_code, 403)
        self.assertEqual(self.client.post("/api/echo", headers=CSRF).status_code, 200)
        self.assertEqual(self.client.get("/api/ping").status_code, 200)

    def test_csrf_checked_before_login_for_unauthenticated_writes(self):
        self.assertEqual(self.client.post("/api/echo").status_code, 403)
        self.assertEqual(self.client.post("/api/echo", headers=CSRF).status_code, 401)

    def test_options_preflight_is_not_blocked(self):
        self.assertNotIn(self.client.options("/api/ping").status_code, (401, 403))

    def test_external_prefix_is_exempt_from_login_and_csrf(self):
        app = make_app(self.clock, external_prefixes=("/api/webhook/zalo/",))
        c = app.test_client()
        self.assertEqual(c.post("/api/webhook/zalo/event").status_code, 200)
        self.assertEqual(self.client.post("/api/webhook/zalo/event").status_code, 403)  # mặc định KHÔNG miễn

    def test_extra_public_path_only_skips_login(self):
        app = make_app(self.clock, public_paths=("/api/health", "/api/ping"))
        c = app.test_client()
        self.assertEqual(c.get("/api/ping").status_code, 200)
        self.assertEqual(c.post("/api/echo", headers=CSRF).status_code, 401)

    def test_auth_responses_are_not_cacheable(self):
        r = self.client.get("/api/auth/me")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")


if __name__ == "__main__":
    unittest.main()
