-- G3 / E10 ONLY: additive, PostgreSQL 18-compatible, independent from E02.
-- WARNING: CREATE TABLE IF NOT EXISTS alone does not validate a pre-existing table;
-- migrate_e10.py rejects an incompatible pre-existing table before executing this file.
CREATE TABLE IF NOT EXISTS public.du_doan_bien_dong (
    ma_du_doan_bien_dong BIGSERIAL PRIMARY KEY,
    ma_co_phieu INTEGER NOT NULL,
    ngay_du_lieu DATE NOT NULL,
    ngay_tao TIMESTAMPTZ NOT NULL DEFAULT now(),
    so_phien_du_bao INTEGER NOT NULL,
    ten_mo_hinh VARCHAR(30) NOT NULL,
    phien_ban_artifact VARCHAR(60) NOT NULL,
    experiment_id VARCHAR(100) NOT NULL,
    rv5 NUMERIC(20,12) NOT NULL,
    rv20 NUMERIC(20,12) NOT NULL,
    rv60 NUMERIC(20,12) NOT NULL,
    gia_tri_log_du_doan NUMERIC(20,12) NOT NULL,
    bien_dong_du_doan NUMERIC(20,12) NOT NULL,
    don_vi VARCHAR(100) NOT NULL,
    research_status VARCHAR(50) NOT NULL,
    trang_thai VARCHAR(30) NOT NULL,
    nguon_gia VARCHAR(30),
    source_sha256 CHAR(64) NOT NULL,
    artifact_sha256 CHAR(64) NOT NULL,
    ngay_huan_luyen_den DATE NOT NULL,
    canh_bao JSONB NOT NULL DEFAULT '[]'::jsonb,
    CONSTRAINT du_doan_bien_dong_ma_co_phieu_fkey FOREIGN KEY (ma_co_phieu)
        REFERENCES public.co_phieu(ma_co_phieu) ON DELETE RESTRICT,
    CONSTRAINT du_doan_bien_dong_unique_key UNIQUE
        (ma_co_phieu, ngay_du_lieu, so_phien_du_bao, experiment_id, ten_mo_hinh, phien_ban_artifact),
    CONSTRAINT du_doan_bien_dong_horizon_check CHECK (so_phien_du_bao = 5),
    CONSTRAINT du_doan_bien_dong_model_check CHECK (ten_mo_hinh = 'HAR_OLS'),
    CONSTRAINT du_doan_bien_dong_vol_check CHECK (bien_dong_du_doan >= 0),
    CONSTRAINT du_doan_bien_dong_status_check CHECK (trang_thai IN ('OK')),
    CONSTRAINT du_doan_bien_dong_source_hash_check CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT du_doan_bien_dong_artifact_hash_check CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT du_doan_bien_dong_warning_check CHECK (jsonb_typeof(canh_bao) = 'array')
);

CREATE INDEX IF NOT EXISTS idx_e10_vol_symbol_asof_created
    ON public.du_doan_bien_dong (ma_co_phieu, ngay_du_lieu DESC, ngay_tao DESC);

COMMENT ON TABLE public.du_doan_bien_dong IS
    'E10 HAR_OLS: 5-session future realized volatility (daily RMS log-return), independent from E02; fraction, not annualized.';
COMMENT ON COLUMN public.du_doan_bien_dong.bien_dong_du_doan IS
    'exp(pred_log)-1e-4; 5 future sessions daily RMS log-return, fraction, NOT annualized, not predicted return or direction.';
COMMENT ON COLUMN public.du_doan_bien_dong.gia_tri_log_du_doan IS
    'HAR_OLS linear predicted log of future daily RMS plus 1e-4.';
COMMENT ON COLUMN public.du_doan_bien_dong.don_vi IS
    'daily_log_return_rms (fraction, chưa annualize)';
COMMENT ON COLUMN public.du_doan_bien_dong.research_status IS
    'dev_pass_unconfirmed: PASS only in development folds 1-3; Fold 4 NOT confirmed.';
COMMENT ON COLUMN public.du_doan_bien_dong.source_sha256 IS
    'SHA-256 of final 61 ascending YYYY-MM-DD:canonical_decimal Close lines, LF-separated, no terminal LF.';
COMMENT ON COLUMN public.du_doan_bien_dong.trang_thai IS
    'OK: successful prediction only. Stale/error/conflict results are NOT inserted.';
