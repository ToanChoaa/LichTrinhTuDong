"""Gửi email giao dịch (xác thực email, đặt lại mật khẩu) qua API HTTPS của Brevo hoặc Resend.

Render gói free chặn cổng SMTP nên không dùng SMTP trực tiếp. Chỉ cần thư viện chuẩn (urllib).

Biến môi trường:
  MAIL_PROVIDER   brevo | resend | (trống = không gửi, chỉ ghi log)
  MAIL_API_KEY    khóa API của nhà cung cấp (BẮT BUỘC khi có MAIL_PROVIDER)
  MAIL_FROM       địa chỉ người gửi đã được nhà cung cấp xác minh
  MAIL_FROM_NAME  tên hiển thị (mặc định "StockTrain")
  APP_BASE_URL    gốc của web để dựng liên kết trong email, ví dụ https://stocktrain-web.onrender.com

send_email KHÔNG BAO GIỜ ném lỗi và KHÔNG ghi nội dung/token/khóa API vào log: trả True/False.
"""
import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("mailer")
TIMEOUT_SECONDS = 8


def _env(name, default=""):
    return (os.getenv(name) or default).strip()


def app_base_url():
    return _env("APP_BASE_URL", "http://localhost:5173").rstrip("/")


def _post_json(url, headers, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 (URL cố định, https)
        return response.status


def send_email(to_address, subject, html, text):
    provider = _env("MAIL_PROVIDER").lower()
    api_key = _env("MAIL_API_KEY")
    sender = _env("MAIL_FROM")
    sender_name = _env("MAIL_FROM_NAME", "StockTrain")
    if not provider:
        log.warning("MAIL_PROVIDER chưa cấu hình: email KHÔNG được gửi")
        return False
    if not api_key or not sender:
        log.error("Thiếu MAIL_API_KEY hoặc MAIL_FROM: email KHÔNG được gửi")
        return False
    try:
        if provider == "brevo":
            status = _post_json(
                "https://api.brevo.com/v3/smtp/email", {"api-key": api_key},
                {"sender": {"name": sender_name, "email": sender}, "to": [{"email": to_address}],
                 "subject": subject, "htmlContent": html, "textContent": text})
        elif provider == "resend":
            status = _post_json(
                "https://api.resend.com/emails", {"Authorization": f"Bearer {api_key}"},
                {"from": f"{sender_name} <{sender}>", "to": [to_address], "subject": subject,
                 "html": html, "text": text})
        else:
            log.error("MAIL_PROVIDER không hợp lệ (dùng brevo hoặc resend)")
            return False
        ok = 200 <= status < 300
        log.info("Gửi email qua %s: HTTP %s", provider, status)
        return ok
    except urllib.error.HTTPError as exc:
        log.error("Gửi email qua %s thất bại: HTTP %s", provider, exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.error("Gửi email qua %s thất bại: %s", provider, type(exc).__name__)
    return False


def _layout(title, intro, button_text, link, note):
    html = (
        '<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;color:#111">'
        f'<h2 style="margin:0 0 12px">{title}</h2><p>{intro}</p>'
        f'<p><a href="{link}" style="display:inline-block;padding:10px 18px;background:#0ea5e9;'
        f'color:#fff;text-decoration:none;border-radius:6px">{button_text}</a></p>'
        f'<p style="font-size:13px;color:#555">Hoặc mở liên kết: <br>{link}</p>'
        f'<p style="font-size:13px;color:#555">{note}</p></div>'
    )
    text = f"{title}\n\n{intro}\n\n{link}\n\n{note}\n"
    return html, text


def send_verification_email(to_address, token):
    link = f"{app_base_url()}/verify-email?token={token}"
    html, text = _layout(
        "Xác thực email StockTrain", "Cảm ơn bạn đã đăng ký. Bấm nút bên dưới để xác thực địa chỉ email.",
        "Xác thực email", link, "Liên kết có hiệu lực trong 24 giờ. Nếu bạn không đăng ký, hãy bỏ qua email này.")
    return send_email(to_address, "Xác thực email tài khoản StockTrain", html, text)


def send_password_reset_email(to_address, token):
    link = f"{app_base_url()}/reset-password?token={token}"
    html, text = _layout(
        "Đặt lại mật khẩu StockTrain", "Chúng tôi nhận được yêu cầu đặt lại mật khẩu cho tài khoản của bạn.",
        "Đặt lại mật khẩu", link,
        "Liên kết có hiệu lực trong 30 phút và chỉ dùng được một lần. Nếu bạn không yêu cầu, hãy bỏ qua email này.")
    return send_email(to_address, "Đặt lại mật khẩu StockTrain", html, text)
