-- Bảng token_xac_thuc (dùng cho yêu cầu quên mật khẩu, loai='forgot_request') và cột nguoi_dung.email_da_xac_thuc.
-- Chạy lại nhiều lần vẫn an toàn (idempotent). Không còn gửi email.
-- Chạy bằng:  psql "<chuỗi kết nối>" -v ON_ERROR_STOP=1 -f scripts/migrations/001_email_auth.sql
BEGIN;

-- Tài khoản đã tồn tại trước tính năng này được coi là đã xác thực (không bị khóa ngoài hệ thống).
-- Cột mới tạo với mặc định true cho hàng cũ, sau đó đổi mặc định về false cho tài khoản đăng ký mới.
ALTER TABLE nguoi_dung ADD COLUMN IF NOT EXISTS email_da_xac_thuc boolean NOT NULL DEFAULT true;
ALTER TABLE nguoi_dung ALTER COLUMN email_da_xac_thuc SET DEFAULT false;

CREATE TABLE IF NOT EXISTS token_xac_thuc (
    ma_token       serial PRIMARY KEY,
    ma_nguoi_dung  integer NOT NULL REFERENCES nguoi_dung(ma_nguoi_dung) ON DELETE CASCADE,
    loai           varchar(20) NOT NULL,
    token_bam      varchar(64) NOT NULL UNIQUE,
    het_han        timestamptz NOT NULL,
    da_dung_luc    timestamptz,
    ngay_tao       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_token_xac_thuc_nguoi_dung ON token_xac_thuc (ma_nguoi_dung);

COMMIT;
