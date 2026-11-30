from datetime import datetime

from sqlalchemy.dialects.postgresql import ENUM, JSONB
from app.extensions import db

# ── Các ENUM khai báo trong CoPhieu_KLCN.sql ──
# create_type=False: type đã có sẵn trong DB, không để SQLAlchemy tạo lại.
# GIÁ TRỊ enum lấy theo file SQL (viết HOA). Nếu DB thật của bạn tạo enum từ trước
# với giá trị khác, kiểm tra bằng:  SELECT enum_range(NULL::loai_mo_hinh_enum);
loai_mo_hinh_enum = ENUM(
    "LINEAR_REGRESSION", "RANDOM_FOREST", "XGBOOST", "SVR", "LSTM",
    name="loai_mo_hinh_enum", create_type=False,
)
tap_du_lieu_enum = ENUM("TRAIN", "VAL", "TEST", name="tap_du_lieu_enum", create_type=False)
loai_chu_ky_enum = ENUM("SHORT_TERM", "MEDIUM_TERM", "LONG_TERM", name="loai_chu_ky_enum", create_type=False)
xu_huong_enum = ENUM("UP", "DOWN", "SIDEWAYS", name="xu_huong_enum", create_type=False)
muc_rui_ro_enum = ENUM("LOW", "MEDIUM", "HIGH", name="muc_rui_ro_enum", create_type=False)
tin_hieu_enum = ENUM("BUY", "SELL", "HOLD", name="tin_hieu_enum", create_type=False)
kenh_enum = ENUM("WEB", "ZALO", name="kenh_enum", create_type=False)
nguoi_gui_enum = ENUM("USER", "BOT", name="nguoi_gui_enum", create_type=False)


def _ts(**kw):
    """Cột timestamptz NOT NULL DEFAULT now()."""
    return db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now(), **kw)


# ── Nhóm 1: Người dùng & phân quyền ──
class VaiTro(db.Model):
    __tablename__ = "vai_tro"
    ma_vai_tro = db.Column(db.Integer, primary_key=True)          # khóa chính
    ky_hieu = db.Column(db.String(20), unique=True, nullable=False)  # 'admin' / 'user'
    ten_vai_tro = db.Column(db.String(50), nullable=False)
    nguoi_dung = db.relationship("NguoiDung", back_populates="vai_tro")


class NguoiDung(db.Model):
    __tablename__ = "nguoi_dung"
    ma_nguoi_dung = db.Column(db.Integer, primary_key=True)
    ten_dang_nhap = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    mat_khau_bam = db.Column(db.String(255), nullable=False)
    ho_ten = db.Column(db.String(100))
    ma_vai_tro = db.Column(db.Integer, db.ForeignKey("vai_tro.ma_vai_tro"), nullable=False)
    dang_hoat_dong = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    # Không còn xác thực email (chỉ kiểm tra định dạng): luôn true khi tạo mới. Cột giữ lại để khỏi cần migration ngược.
    email_da_xac_thuc = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    ngay_tao = _ts()
    ngay_cap_nhat = db.Column(db.DateTime(timezone=True), nullable=False,
                              server_default=db.func.now(), onupdate=datetime.utcnow)
    dang_nhap_lan_cuoi = db.Column(db.DateTime(timezone=True))
    vai_tro = db.relationship("VaiTro", back_populates="nguoi_dung")


class TokenXacThuc(db.Model):
    """Yêu cầu "quên mật khẩu" (loai='forgot_request'): da_dung_luc rỗng = đang chờ quản trị viên xử lý."""
    __tablename__ = "token_xac_thuc"
    ma_token = db.Column(db.Integer, primary_key=True)
    ma_nguoi_dung = db.Column(db.Integer, db.ForeignKey("nguoi_dung.ma_nguoi_dung", ondelete="CASCADE"),
                              nullable=False, index=True)
    loai = db.Column(db.String(20), nullable=False)  # 'forgot_request'
    token_bam = db.Column(db.String(64), unique=True, nullable=False)
    het_han = db.Column(db.DateTime(timezone=True), nullable=False)
    da_dung_luc = db.Column(db.DateTime(timezone=True))
    ngay_tao = _ts()


# ── Nhóm 2: Chức năng 01 — Quản lý dữ liệu cổ phiếu ──
class CoPhieu(db.Model):
    __tablename__ = "co_phieu"
    ma_co_phieu = db.Column(db.Integer, primary_key=True)          # khóa chính (số)
    ky_hieu = db.Column(db.String(10), unique=True, nullable=False)  # mã chữ: VNM, VCB...
    ten_cong_ty = db.Column(db.String(150), nullable=False)
    san_giao_dich = db.Column(db.String(20))
    nganh = db.Column(db.String(100))
    dang_hoat_dong = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    ngay_tao = _ts()


class GiaCoPhieu(db.Model):
    __tablename__ = "gia_co_phieu"
    __table_args__ = (db.UniqueConstraint("ma_co_phieu", "ngay_giao_dich"),)
    ma_gia = db.Column(db.BigInteger, primary_key=True)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    ngay_giao_dich = db.Column(db.Date, nullable=False)
    gia_mo_cua = db.Column(db.Numeric(18, 4), nullable=False)
    gia_cao_nhat = db.Column(db.Numeric(18, 4), nullable=False)
    gia_thap_nhat = db.Column(db.Numeric(18, 4), nullable=False)
    gia_dong_cua = db.Column(db.Numeric(18, 4), nullable=False)
    khoi_luong = db.Column(db.BigInteger, nullable=False)
    nguon = db.Column(db.String(30), default="KBS", server_default="KBS")
    ngay_tao = _ts()


# ── Nhóm 3: Chức năng 02 — Phân tích dữ liệu cổ phiếu ──
class ChiBaoKyThuat(db.Model):
    __tablename__ = "chi_bao_ky_thuat"
    __table_args__ = (db.UniqueConstraint("ma_co_phieu", "ngay_giao_dich"),)
    ma_chi_bao = db.Column(db.BigInteger, primary_key=True)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    ngay_giao_dich = db.Column(db.Date, nullable=False)
    ma_20 = db.Column(db.Numeric(18, 6))
    sma_50 = db.Column(db.Numeric(18, 6))
    ema_20 = db.Column(db.Numeric(18, 6))
    rsi_14 = db.Column(db.Numeric(10, 4))
    macd = db.Column(db.Numeric(18, 6))
    macd_signal = db.Column(db.Numeric(18, 6))
    bb_upper = db.Column(db.Numeric(18, 6))
    bb_lower = db.Column(db.Numeric(18, 6))
    bb_width = db.Column(db.Numeric(18, 6))
    atr_14 = db.Column(db.Numeric(18, 6))
    atr_pct = db.Column(db.Numeric(10, 6))
    obv = db.Column(db.Numeric(20, 2))
    do_lech_chuan_20 = db.Column(db.Numeric(18, 6))
    gia_so_voi_sma50 = db.Column(db.Numeric(10, 6))
    mfi_14 = db.Column(db.Numeric(10, 4))
    ngay_tao = _ts()


# ── Nhóm 4: Chức năng 03 — Huấn luyện mô hình ML ──
class MoHinhML(db.Model):
    __tablename__ = "mo_hinh_ml"
    ma_mo_hinh = db.Column(db.Integer, primary_key=True)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    loai_mo_hinh = db.Column(loai_mo_hinh_enum, nullable=False)
    so_ngay_du_bao = db.Column(db.Integer, nullable=False, default=5, server_default="5")
    hat_giong = db.Column(db.Integer, nullable=False, default=42, server_default="42")
    sieu_tham_so = db.Column(JSONB)
    danh_sach_dac_trung = db.Column(JSONB)
    ngay_bat_dau_train = db.Column(db.Date)
    ngay_ket_thuc_train = db.Column(db.Date)
    ngay_bat_dau_val = db.Column(db.Date)
    ngay_ket_thuc_val = db.Column(db.Date)
    ngay_bat_dau_test = db.Column(db.Date)
    ngay_ket_thuc_test = db.Column(db.Date)
    duong_dan_mo_hinh = db.Column(db.Text)
    la_mo_hinh_tot_nhat = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    ngay_huan_luyen = _ts()

    chi_so_mo_hinh = db.relationship("ChiSoMoHinh", backref="mo_hinh", cascade="all, delete-orphan")


class ChiSoMoHinh(db.Model):
    __tablename__ = "chi_so_mo_hinh"
    ma_chi_so = db.Column(db.BigInteger, primary_key=True)
    ma_mo_hinh = db.Column(db.Integer, db.ForeignKey("mo_hinh_ml.ma_mo_hinh", ondelete="CASCADE"), nullable=False)
    tap_du_lieu = db.Column(tap_du_lieu_enum, nullable=False)
    mae = db.Column(db.Numeric(12, 6))
    mse = db.Column(db.Numeric(12, 6))
    rmse = db.Column(db.Numeric(12, 6))
    r2 = db.Column(db.Numeric(10, 4))
    do_chinh_xac_huong = db.Column(db.Numeric(6, 2))
    so_mau_huong = db.Column(db.Integer)
    p_value_do_chinh_xac_huong = db.Column(db.Numeric(10, 6))
    ngay_danh_gia = _ts()


# ── Nhóm 5: Chức năng 04 — Dự báo lợi nhuận cổ phiếu ──
class DuDoan(db.Model):
    __tablename__ = "du_doan"
    ma_du_doan = db.Column(db.BigInteger, primary_key=True)
    ma_mo_hinh = db.Column(db.Integer, db.ForeignKey("mo_hinh_ml.ma_mo_hinh"), nullable=False)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    ngay_du_doan = db.Column(db.Date, nullable=False)
    loai_chu_ky = db.Column(loai_chu_ky_enum, nullable=False)
    so_ngay_du_bao = db.Column(db.Integer, nullable=False)
    ngay_muc_tieu = db.Column(db.Date, nullable=False)
    loi_nhuan_du_doan = db.Column(db.Numeric(10, 6), nullable=False)
    xu_huong_du_doan = db.Column(xu_huong_enum, nullable=False)
    muc_rui_ro = db.Column(muc_rui_ro_enum, nullable=False)
    ngay_tao = _ts()


class TinHieuGiaoDich(db.Model):
    __tablename__ = "tin_hieu_giao_dich"
    __table_args__ = (db.UniqueConstraint("ma_mo_hinh", "ngay_tin_hieu"),)
    ma_tin_hieu = db.Column(db.BigInteger, primary_key=True)
    ma_mo_hinh = db.Column(db.Integer, db.ForeignKey("mo_hinh_ml.ma_mo_hinh"), nullable=False)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    ngay_tin_hieu = db.Column(db.Date, nullable=False)
    tin_hieu = db.Column(tin_hieu_enum, nullable=False)
    nguong_tang = db.Column(db.Numeric(10, 6))
    nguong_giam = db.Column(db.Numeric(10, 6))
    loi_nhuan_du_doan = db.Column(db.Numeric(10, 6))
    ngay_tao = _ts()


# ── Nhóm 6: Chức năng 05 — Đánh giá và so sánh mô hình ──
class KetQuaBacktest(db.Model):
    __tablename__ = "ket_qua_backtest"
    ma_ket_qua = db.Column(db.BigInteger, primary_key=True)
    ma_mo_hinh = db.Column(db.Integer, db.ForeignKey("mo_hinh_ml.ma_mo_hinh"), nullable=False)
    ma_co_phieu = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"), nullable=False)
    so_fold = db.Column(db.Integer)
    che_do_thi_truong = db.Column(db.String(20))
    ngay_bat_dau_test = db.Column(db.Date)
    ngay_ket_thuc_test = db.Column(db.Date)
    loi_nhuan_chien_luoc_gop = db.Column(db.Numeric(10, 4))
    loi_nhuan_chien_luoc_rong = db.Column(db.Numeric(10, 4))
    loi_nhuan_benchmark = db.Column(db.Numeric(10, 4))
    alpha = db.Column(db.Numeric(10, 4))
    so_giao_dich = db.Column(db.Integer)
    so_lenh_mua = db.Column(db.Integer)
    so_lenh_ban = db.Column(db.Integer)
    so_lenh_giu = db.Column(db.Integer)
    ty_le_phi_giao_dich = db.Column(db.Numeric(6, 4), default=0.002, server_default="0.002")
    ngay_tao = _ts()


# ── Nhóm 7: Chatbot Agentic AI (Zalo OA, MCP) ──
class CuocHoiThoaiChatbot(db.Model):
    __tablename__ = "cuoc_hoi_thoai_chatbot"
    ma_hoi_thoai = db.Column(db.BigInteger, primary_key=True)
    ma_nguoi_dung = db.Column(db.Integer, db.ForeignKey("nguoi_dung.ma_nguoi_dung"))
    ma_zalo = db.Column(db.String(50))
    kenh = db.Column(kenh_enum, nullable=False)
    bat_dau_luc = _ts()
    ket_thuc_luc = db.Column(db.DateTime(timezone=True))

    tin_nhan = db.relationship("TinNhanChatbot", backref="hoi_thoai", cascade="all, delete-orphan")


class TinNhanChatbot(db.Model):
    __tablename__ = "tin_nhan_chatbot"
    ma_tin_nhan = db.Column(db.BigInteger, primary_key=True)
    ma_hoi_thoai = db.Column(db.BigInteger,
                             db.ForeignKey("cuoc_hoi_thoai_chatbot.ma_hoi_thoai", ondelete="CASCADE"),
                             nullable=False)
    nguoi_gui = db.Column(nguoi_gui_enum, nullable=False)
    noi_dung = db.Column(db.Text, nullable=False)
    y_dinh_phat_hien = db.Column(db.String(50))
    ma_co_phieu_lien_quan = db.Column(db.Integer, db.ForeignKey("co_phieu.ma_co_phieu"))
    ngay_tao = _ts()
