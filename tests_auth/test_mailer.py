"""app/mailer.py: không gọi mạng thật (urlopen được giả lập); không bao giờ ném lỗi, không ghi khóa API vào log."""
import json
import os
import unittest
import urllib.error
from unittest import mock

from app import mailer

KEY = "key-" + "z9x8c7v6b5n4"  # giá trị giả, chỉ dùng trong test


class _Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def env(**kw):
    base = {"MAIL_PROVIDER": "", "MAIL_API_KEY": "", "MAIL_FROM": "", "APP_BASE_URL": "https://web.example.test/"}
    base.update(kw)
    return mock.patch.dict(os.environ, base)


class MailerTests(unittest.TestCase):
    def test_no_provider_or_missing_key_sends_nothing(self):
        with env(), mock.patch("urllib.request.urlopen") as op:
            self.assertFalse(mailer.send_email("a@b.test", "s", "<p>h</p>", "t"))
            op.assert_not_called()
        with env(MAIL_PROVIDER="brevo"), mock.patch("urllib.request.urlopen") as op:
            self.assertFalse(mailer.send_email("a@b.test", "s", "<p>h</p>", "t"))
            op.assert_not_called()

    def test_brevo_request_shape(self):
        with env(MAIL_PROVIDER="brevo", MAIL_API_KEY=KEY, MAIL_FROM="no-reply@example.test"), \
                mock.patch("urllib.request.urlopen", return_value=_Resp(201)) as op:
            self.assertTrue(mailer.send_email("a@b.test", "Chủ đề", "<p>h</p>", "t"))
            req = op.call_args[0][0]
            self.assertEqual(req.full_url, "https://api.brevo.com/v3/smtp/email")
            self.assertEqual(req.get_header("Api-key"), KEY)
            body = json.loads(req.data)
            self.assertEqual(body["to"], [{"email": "a@b.test"}])
            self.assertEqual(body["sender"]["email"], "no-reply@example.test")

    def test_resend_request_shape(self):
        with env(MAIL_PROVIDER="resend", MAIL_API_KEY=KEY, MAIL_FROM="no-reply@example.test"), \
                mock.patch("urllib.request.urlopen", return_value=_Resp(200)) as op:
            self.assertTrue(mailer.send_email("a@b.test", "s", "<p>h</p>", "t"))
            req = op.call_args[0][0]
            self.assertEqual(req.full_url, "https://api.resend.com/emails")
            self.assertEqual(req.get_header("Authorization"), f"Bearer {KEY}")
            self.assertEqual(json.loads(req.data)["to"], ["a@b.test"])

    def test_failures_return_false_and_never_log_the_key_or_address(self):
        errors = [urllib.error.HTTPError("u", 401, "no", {}, None), urllib.error.URLError("down"), TimeoutError()]
        for err in errors:
            with env(MAIL_PROVIDER="brevo", MAIL_API_KEY=KEY, MAIL_FROM="no-reply@example.test"), \
                    mock.patch("urllib.request.urlopen", side_effect=err), \
                    self.assertLogs("mailer", level="DEBUG") as logs:
                self.assertFalse(mailer.send_email("secret.person@b.test", "s", "<p>h</p>", "t"))
            joined = "\n".join(logs.output)
            self.assertNotIn(KEY, joined)
            self.assertNotIn("secret.person", joined)

    def test_links_use_app_base_url_without_double_slash(self):
        with env(MAIL_PROVIDER="resend", MAIL_API_KEY=KEY, MAIL_FROM="n@example.test"), \
                mock.patch("urllib.request.urlopen", return_value=_Resp(200)) as op:
            mailer.send_verification_email("a@b.test", "tok123")
            self.assertIn("https://web.example.test/verify-email?token=tok123", json.loads(op.call_args[0][0].data)["html"])
            mailer.send_password_reset_email("a@b.test", "tok456")
            self.assertIn("https://web.example.test/reset-password?token=tok456", json.loads(op.call_args[0][0].data)["html"])


if __name__ == "__main__":
    unittest.main()
