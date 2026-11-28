"""Test scripts/seed_auth.py bằng kết nối GIẢ (không CSDL, không đọc .env).

- Các test gọi main() bắt stdout/stderr vào io.StringIO nên KHÔNG phụ thuộc bảng mã console.
- Hai test cuối chạy script THẬT (khối `if __name__ == "__main__"`) trong tiến trình con có stdout qua đường ống,
  PYTHONUTF8 không đặt và bảng mã stdout ép về cp1252 (như console/đường ống Windows mặc định).
  Kết nối và cấu hình CSDL trong tiến trình con được thay bằng bản giả: không có kết nối thật nào.
"""
import contextlib
import importlib.util
import io
import os
import secrets
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "seed_auth.py"
spec = importlib.util.spec_from_file_location("seed_auth", SCRIPT)
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        flat = " ".join(sql.split())
        if self.conn.fail_on and self.conn.fail_on in flat:
            raise RuntimeError("simulated database error")
        self.conn.statements.append((flat, params))

    def fetchall(self):
        return [("user",)]

    def fetchone(self):
        return (0,)


class FakeConn:
    def __init__(self, fail_on=None):
        self.statements = []
        self.fail_on = fail_on
        self.readonly = False
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.output = ""

    def set_session(self, readonly=False):
        self.readonly = readonly

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def run(argv, env=None, password=None, fail_on=None):
    """Call main() with a fake connection. stdout/stderr go to StringIO, so the result never depends on the console
    encoding. Asserts that neither the password nor the stored hash is ever printed."""
    conn = FakeConn(fail_on)
    prompted = secrets.token_urlsafe(12)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = seed.main(argv, connect=lambda: conn, getpass_fn=lambda _p: prompted, env=env or {})
    conn.output = out.getvalue() + err.getvalue()
    hashes = [p for _, params in conn.statements if params for p in params
              if isinstance(p, str) and p.startswith(("scrypt:", "pbkdf2:"))]
    for secret in [password, prompted, *hashes]:
        if secret:
            assert secret not in conn.output, "a secret or hash was printed"
    return code, conn


class SeedTests(unittest.TestCase):
    def test_default_is_dry_run_read_only_and_never_writes(self):
        code, conn = run(["--admin-email", "a@example.test"])
        self.assertEqual(code, 0)
        self.assertTrue(conn.readonly)
        self.assertFalse(conn.committed)
        self.assertTrue(all(s.startswith("SELECT") for s, _ in conn.statements))
        self.assertIn("[DRY-RUN] Không ghi gì vào CSDL.", conn.output)  # output really was captured
        self.assertIn("sẽ chèn", conn.output)

    def test_apply_requires_confirm_backup(self):
        code, conn = run(["--apply", "--admin-email", "a@example.test"])
        self.assertEqual(code, 2)
        self.assertEqual(conn.statements, [])
        self.assertIn("--confirm-backup", conn.output)

    def test_apply_is_idempotent_sql_and_never_stores_plain_password(self):
        pw = secrets.token_urlsafe(12)
        code, conn = run(["--apply", "--confirm-backup", "--admin-email", "a@example.test"],
                         env={"AUTH_SEED_ADMIN_PASSWORD": pw}, password=pw)
        self.assertEqual(code, 0)
        self.assertTrue(conn.committed)
        sql = [s for s, _ in conn.statements]
        self.assertTrue(any("INSERT INTO vai_tro" in s and "ON CONFLICT (ky_hieu) DO NOTHING" in s for s in sql))
        self.assertTrue(any("INSERT INTO nguoi_dung" in s and "NOT EXISTS" in s for s in sql))
        params = [p for _, p in conn.statements if p]
        self.assertFalse(any(pw in map(str, p) for p in params))  # only the hash is written
        self.assertIn("Đã tạo admin.", conn.output)

    def test_weak_password_is_refused(self):
        code, conn = run(["--apply", "--confirm-backup", "--admin-email", "a@example.test"],
                         env={"AUTH_SEED_ADMIN_PASSWORD": "short"}, password="short")
        self.assertEqual(code, 2)
        self.assertEqual(conn.statements, [])

    def test_invalid_email_is_refused(self):
        code, _ = run(["--admin-email", "nope"])
        self.assertEqual(code, 2)


class TransactionOrderTests(unittest.TestCase):
    """_apply() commits BEFORE it prints anything."""

    ARGS = ["--apply", "--confirm-backup", "--admin-email", "a@example.test"]

    def test_a_print_failure_after_the_write_cannot_undo_or_lose_it(self):
        pw = secrets.token_urlsafe(12)
        conn = FakeConn()
        boom = UnicodeEncodeError("charmap", "Đ", 0, 1, "character maps to <undefined>")
        with mock.patch("builtins.print", side_effect=boom):
            with self.assertRaises(UnicodeEncodeError):
                seed.main(self.ARGS, connect=lambda: conn, env={"AUTH_SEED_ADMIN_PASSWORD": pw})
        self.assertTrue(conn.committed, "data was committed before the first print")
        self.assertFalse(conn.rolled_back, "a failing print must never roll the transaction back")
        self.assertTrue(conn.closed, "the connection is still closed")
        self.assertTrue(any("INSERT INTO nguoi_dung" in s for s, _ in conn.statements))

    def test_a_failing_statement_rolls_back_and_commits_nothing(self):
        pw = secrets.token_urlsafe(12)
        conn = FakeConn("INSERT INTO nguoi_dung")
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                seed.main(self.ARGS, connect=lambda: conn, env={"AUTH_SEED_ADMIN_PASSWORD": pw})
        self.assertTrue(conn.rolled_back)
        self.assertFalse(conn.committed)
        self.assertTrue(conn.closed)


# Replaces the database configuration with a fake BEFORE running the real script entry point
# (`runpy.run_path(..., run_name="__main__")`), so nothing touches .env or a database.
DRIVER = r'''
import runpy, sys, types
cfg = types.ModuleType("stocktrain_e02.config")
cfg.db_kwargs = lambda: {"dbname": "klcn284"}
class Cur:
    rowcount = 1
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None): pass
    def fetchall(self): return [("user",)]
    def fetchone(self): return (0,)
class Conn:
    def set_session(self, readonly=False): pass
    def cursor(self): return Cur()
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass
cfg.connection = lambda: Conn()
pkg = types.ModuleType("stocktrain_e02")
pkg.config = cfg
sys.modules["stocktrain_e02"] = pkg
sys.modules["stocktrain_e02.config"] = cfg
script = "__SCRIPT__"
sys.argv = [script] + sys.argv[1:]
runpy.run_path(script, run_name="__main__")
'''


def run_real_script(*args, password=None):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "AUTH_SEED_ADMIN_PASSWORD")}
    # Force a Western stdout code page so the test behaves the same on every OS (default piped stdout on Windows).
    env.update(PYTHONIOENCODING="cp1252", PYTHONDONTWRITEBYTECODE="1")
    if password:
        env["AUTH_SEED_ADMIN_PASSWORD"] = password
    proc = subprocess.run([sys.executable, "-B", "-c", DRIVER.replace("__SCRIPT__", str(SCRIPT).replace("\\", "\\\\")), *args],
                          cwd=ROOT, env=env, capture_output=True, timeout=120)
    return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8", errors="replace")


class RealScriptEntryPointTests(unittest.TestCase):
    def test_dry_run_with_piped_stdout_and_no_utf8_mode_exits_0_and_prints_vietnamese(self):
        code, out, err = run_real_script("--admin-email", "a@example.test")
        self.assertEqual(code, 0, err)
        self.assertIn("[DRY-RUN] Không ghi gì vào CSDL.", out)
        self.assertIn("sẽ chèn", out)
        self.assertNotIn("UnicodeEncodeError", err)

    def test_apply_with_piped_stdout_and_no_utf8_mode_exits_0_and_never_prints_the_password(self):
        pw = secrets.token_urlsafe(12)
        code, out, err = run_real_script("--apply", "--confirm-backup", "--admin-email", "a@example.test", password=pw)
        self.assertEqual(code, 0, err)
        self.assertIn("Đã seed vai_tro (idempotent).", out)
        self.assertNotIn(pw, out + err)
        self.assertNotIn("UnicodeEncodeError", err)


if __name__ == "__main__":
    unittest.main()
