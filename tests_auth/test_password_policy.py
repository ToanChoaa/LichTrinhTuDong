import unittest

from app.security import validate_password
from tests_auth.helpers import CSRF, AuthTestCase, add_user, login, rand_pw


class PolicyUnitTests(unittest.TestCase):
    def test_needs_all_four_character_kinds(self):
        for weak in ("password", "Password", "Password1", "password1!", "PASSWORD1!"):
            self.assertFalse(validate_password(weak), weak)
        self.assertTrue(validate_password("Passw0rd!"))

    def test_admin_and_user_accounts_are_exempt_from_the_character_rule_only(self):
        for name in ("admin", "user", "Admin", " USER "):
            self.assertTrue(validate_password("simple123", username=name), name)
            self.assertFalse(validate_password("short", username=name), name)  # length still applies
        self.assertFalse(validate_password("simple123", username="alice"))


class PolicyEndpointTests(AuthTestCase):
    def test_register_rejects_weak_even_for_the_names_admin_and_user(self):
        for i, name in enumerate(("alice", "user", "admin")):
            r = self.client.post("/api/auth/register", headers=CSRF, json={
                "ten_dang_nhap": name, "email": f"{i}@example.test", "password": "simple1234"})
            self.assertEqual(r.status_code, 400, name)

    def test_change_password_exempt_for_user_account_but_not_for_others(self):
        add_user(self.app, "user", "oldsimple1")
        add_user(self.app, "bob", rand_pw())
        self.assertEqual(login(self.client, "user", "oldsimple1").status_code, 200)
        r = self.client.post("/api/auth/change-password", json={"old_password": "oldsimple1", "new_password": "newsimple2"},
                             headers=CSRF)
        self.assertEqual(r.status_code, 200)

        bob_pw = rand_pw()
        add_user(self.app, "carol", bob_pw)
        other = self.app.test_client()
        self.assertEqual(login(other, "carol", bob_pw).status_code, 200)
        r = other.post("/api/auth/change-password", json={"old_password": bob_pw, "new_password": "newsimple2"}, headers=CSRF)
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
