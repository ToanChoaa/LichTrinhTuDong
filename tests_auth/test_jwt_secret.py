"""JWT_SECRET_KEY must be present, long enough and not the placeholder from .env.auth.example.

Three layers: the pure check, SecuritySettings.from_env(), and the real start-up of secure_app in a
subprocess (which must refuse to start, with a clear message that never contains the key).
No database connection is made (secure_app only builds the engine lazily), and no value is printed.
"""
import os
import re
import secrets
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from app.security import (
    JWT_SECRET_MESSAGES, PLACEHOLDER_SECRET, SecuritySettings, jwt_secret_problem,
)

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / ".env.auth.example"


def example_value():
    match = re.search(r"^JWT_SECRET_KEY=(.*)$", EXAMPLE.read_text(encoding="utf-8"), re.MULTILINE)
    return match.group(1).strip()


class SecretPolicyTests(unittest.TestCase):
    def test_the_placeholder_constant_is_the_value_in_the_example_file(self):
        self.assertEqual(example_value(), PLACEHOLDER_SECRET)
        self.assertGreaterEqual(len(PLACEHOLDER_SECRET), 32)  # long enough, so only the placeholder rule can stop it

    def test_classification(self):
        self.assertEqual(jwt_secret_problem(None), "missing")
        self.assertEqual(jwt_secret_problem(""), "missing")
        self.assertEqual(jwt_secret_problem("   "), "missing")
        self.assertEqual(jwt_secret_problem("x" * 31), "short")
        self.assertIsNone(jwt_secret_problem("x" * 32))
        self.assertIsNone(jwt_secret_problem(secrets.token_urlsafe(48)))
        self.assertEqual(jwt_secret_problem(PLACEHOLDER_SECRET), "placeholder")
        self.assertEqual(jwt_secret_problem("<changeme>"), "placeholder")  # <...> is always a placeholder
        self.assertEqual(jwt_secret_problem("prefix-dien-khoa-ngau-nhien-" + "a" * 20), "placeholder")

    def test_settings_refuse_each_bad_key_with_its_own_message_and_never_echo_the_key(self):
        cases = {"missing": "", "short": "k" * 10, "placeholder": PLACEHOLDER_SECRET}
        for problem, value in cases.items():
            with self.subTest(problem=problem):
                with self.assertRaises(RuntimeError) as ctx:
                    SecuritySettings(jwt_secret=value)
                self.assertEqual(str(ctx.exception), JWT_SECRET_MESSAGES[problem])
                if value:
                    self.assertNotIn(value, str(ctx.exception))
        self.assertEqual(len(set(JWT_SECRET_MESSAGES.values())), 3)  # three distinct, readable messages

    def test_from_env_missing_short_and_placeholder(self):
        base = {k: v for k, v in os.environ.items() if k != "JWT_SECRET_KEY"}
        for problem, env in {
            "missing": {},
            "short": {"JWT_SECRET_KEY": "short-key"},
            "placeholder": {"JWT_SECRET_KEY": example_value()},
        }.items():
            with self.subTest(problem=problem), mock.patch.dict(os.environ, {**base, **env}, clear=True):
                with self.assertRaises(RuntimeError) as ctx:
                    SecuritySettings.from_env()
                self.assertEqual(str(ctx.exception), JWT_SECRET_MESSAGES[problem])

    def test_from_env_accepts_a_proper_random_key(self):
        with mock.patch.dict(os.environ, {"JWT_SECRET_KEY": secrets.token_urlsafe(48)}):
            self.assertGreaterEqual(len(SecuritySettings.from_env().jwt_secret), 32)


# Hermetic start-up: whether a real <root>/.env.auth exists must not change the outcome, and its content is never
# read. secure_app calls load_dotenv(<root>/.env.auth, override=False); this wrapper turns exactly that call into a
# no-op (every other load_dotenv call, e.g. the pipeline's own .env, still works) before importing secure_app.
DRIVER = r'''
import dotenv
_original = dotenv.load_dotenv
def _skip_env_auth(dotenv_path=None, *args, **kwargs):
    if dotenv_path is not None and str(dotenv_path).replace("\\", "/").endswith("/.env.auth"):
        return False
    return _original(dotenv_path, *args, **kwargs)
dotenv.load_dotenv = _skip_env_auth
import secure_app
'''


def start_secure_app(secret):
    """Import secure_app in a fresh interpreter, ignoring any .env.auth. secret=None leaves JWT_SECRET_KEY unset."""
    env = {k: v for k, v in os.environ.items() if k != "JWT_SECRET_KEY"}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    if secret is not None:
        env["JWT_SECRET_KEY"] = secret
    return subprocess.run([sys.executable, "-B", "-c", DRIVER], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


class SecureAppStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        good = start_secure_app(secrets.token_urlsafe(48))
        if good.returncode != 0:
            raise unittest.SkipTest("secure_app cannot start here even with a valid key (database settings missing?)")

    def assert_refused(self, secret, problem):
        result = start_secure_app(secret)
        self.assertNotEqual(result.returncode, 0, "secure_app must refuse to start")
        self.assertIn(JWT_SECRET_MESSAGES[problem], result.stderr)
        if secret:
            self.assertNotIn(secret, result.stderr + result.stdout)

    def test_refuses_to_start_with_an_empty_key(self):
        self.assert_refused("", "missing")

    def test_refuses_to_start_when_the_key_is_not_set_at_all(self):  # runs whether or not a real .env.auth exists
        self.assert_refused(None, "missing")

    def test_refuses_to_start_with_a_short_key(self):
        self.assert_refused("k" * 20, "short")

    def test_refuses_to_start_with_the_placeholder_from_the_example_file(self):
        self.assert_refused(example_value(), "placeholder")


if __name__ == "__main__":
    unittest.main()
