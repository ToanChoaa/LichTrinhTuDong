"""Seed xác thực: 2 dòng vai_tro ('admin','user') và tài khoản admin đầu tiên.

MẶC ĐỊNH LÀ --dry-run: chỉ SELECT trong giao dịch chỉ-đọc, không ghi gì.
Ghi thật cần: --apply --confirm-backup  (chỉ chạy sau khi đã sao lưu klcn284).

Mật khẩu admin: biến môi trường AUTH_SEED_ADMIN_PASSWORD hoặc nhập tương tác (không echo).
Mật khẩu và hash KHÔNG bao giờ được in ra.

Chạy từ thư mục gốc dự án (cùng môi trường với pipeline):
    .venv-1\\Scripts\\python.exe scripts\\seed_auth.py --admin-email you@example.com            # dry-run
    .venv-1\\Scripts\\python.exe scripts\\seed_auth.py --admin-email you@example.com --apply --confirm-backup
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXPECTED_DB_NAME = "klcn284"
ROLES = (("admin", "Quản trị viên"), ("user", "Người dùng"))


def _default_connect():
    from stocktrain_e02 import config as e02_config  # cùng nguồn kết nối với pipeline

    kw = e02_config.db_kwargs()
    if kw["dbname"] != EXPECTED_DB_NAME:
        print(f"Dừng: CSDL '{kw['dbname']}' khác '{EXPECTED_DB_NAME}'.", file=sys.stderr)
        raise SystemExit(3)
    return e02_config.connection()


def _parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true", help="ghi thật (mặc định: dry-run)")
    p.add_argument("--confirm-backup", action="store_true", help="xác nhận đã sao lưu klcn284 (bắt buộc với --apply)")
    p.add_argument("--admin-username", default="admin")
    p.add_argument("--admin-email", required=True)
    p.add_argument("--admin-name", default=None, help="họ tên (tùy chọn)")
    return p


def main(argv=None, connect=None, getpass_fn=getpass.getpass, env=None):
    from app.security import validate_email, validate_password, validate_username

    env = os.environ if env is None else env
    args = _parser().parse_args(argv)
    email = args.admin_email.strip().lower()
    if not validate_username(args.admin_username):
        print("admin-username không hợp lệ (3-50 ký tự: chữ, số, '.', '_', '-').", file=sys.stderr)
        return 2
    if not validate_email(email):
        print("admin-email không hợp lệ.", file=sys.stderr)
        return 2
    if args.apply and not args.confirm_backup:
        print("Từ chối: --apply cần thêm --confirm-backup (sau khi đã sao lưu klcn284).", file=sys.stderr)
        return 2

    password = None
    if args.apply:
        password = env.get("AUTH_SEED_ADMIN_PASSWORD") or getpass_fn("Mật khẩu admin (không hiển thị): ")
        if not validate_password(password, username=args.admin_username):
            print("Mật khẩu không đạt chính sách (8-128 ký tự).", file=sys.stderr)
            return 2

    conn = (connect or _default_connect)()
    try:
        if not args.apply:
            conn.set_session(readonly=True)
            return _dry_run(conn, args, email, bool(env.get("AUTH_SEED_ADMIN_PASSWORD")))
        return _apply(conn, args, email, password)
    finally:
        conn.close()


def _dry_run(conn, args, email, has_env_password):
    with conn.cursor() as cur:
        cur.execute("SELECT ky_hieu FROM vai_tro WHERE ky_hieu IN ('admin','user')")
        have = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT count(*) FROM nguoi_dung")
        users = cur.fetchone()[0]
        cur.execute(
            "SELECT 1 FROM nguoi_dung WHERE lower(ten_dang_nhap) = lower(%s) OR lower(email) = lower(%s)",
            (args.admin_username, email),
        )
        admin_exists = cur.fetchone() is not None
    print("[DRY-RUN] Không ghi gì vào CSDL.")
    for key, name in ROLES:
        print(f"[DRY-RUN] vai_tro '{key}': {'đã có, bỏ qua' if key in have else f'sẽ chèn ({name})'}")
    print(f"[DRY-RUN] nguoi_dung hiện có {users} dòng.")
    print(f"[DRY-RUN] admin '{args.admin_username}': {'đã tồn tại, bỏ qua' if admin_exists else 'sẽ tạo'}")
    print("[DRY-RUN] Mật khẩu: " + ("sẽ lấy từ AUTH_SEED_ADMIN_PASSWORD" if has_env_password else "sẽ hỏi tương tác khi --apply"))
    return 0


def _apply(conn, args, email, password):
    from werkzeug.security import generate_password_hash

    password_hash = generate_password_hash(password)
    try:
        with conn.cursor() as cur:
            for key, name in ROLES:
                cur.execute(
                    "INSERT INTO vai_tro (ky_hieu, ten_vai_tro) VALUES (%s, %s) ON CONFLICT (ky_hieu) DO NOTHING",
                    (key, name),
                )
            cur.execute(
                """
                INSERT INTO nguoi_dung
                    (ten_dang_nhap, email, mat_khau_bam, ho_ten, ma_vai_tro, dang_hoat_dong, email_da_xac_thuc,
                     ngay_tao, ngay_cap_nhat)
                SELECT %s, %s, %s, %s, ma_vai_tro, true, true, now(), now()
                FROM vai_tro
                WHERE ky_hieu = 'admin'
                  AND NOT EXISTS (
                      SELECT 1 FROM nguoi_dung
                      WHERE lower(ten_dang_nhap) = lower(%s) OR lower(email) = lower(%s)
                  )
                """,
                (args.admin_username, email, password_hash, args.admin_name, args.admin_username, email),
            )
            created = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    print("Đã seed vai_tro (idempotent).")
    print("Đã tạo admin." if created else "Admin đã tồn tại, không thay đổi.")
    return 0


if __name__ == "__main__":
    # When stdout/stderr are redirected or piped on Windows they use the ANSI code page (cp1252), which cannot
    # encode Vietnamese text. Switch them to UTF-8 (replace, never crash) only when run as a script, so main()
    # stays pure and importable. Note: commit happens in _apply() BEFORE any print, so a print failure can
    # never undo or lose the data that was written.
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
