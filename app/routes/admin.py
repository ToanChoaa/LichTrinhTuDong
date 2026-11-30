"""Khu vực quản trị /api/admin/*: CHỈ admin (401 khi chưa đăng nhập, 403 khi không phải admin).

- Quản lý người dùng: danh sách, tạo, sửa (họ tên, email, vai trò, trạng thái), xóa.
- Báo cáo hiệu suất mô hình: cùng dữ liệu với GET /api/model-performance.
Mọi POST/PATCH/DELETE vẫn bắt header X-Requested-With (guard ở app/security.py). Không phản hồi mat_khau_bam.

Quy tắc bắt buộc: không để số tài khoản admin đang hoạt động về 0 (đổi vai trò, vô hiệu hóa, xóa);
admin không xóa được chính tài khoản đang đăng nhập; không xóa tài khoản đã có dữ liệu liên quan
(khóa ngoại cuoc_hoi_thoai_chatbot.ma_nguoi_dung): dùng "vô hiệu hóa" thay thế.
"""
from flask import Blueprint, jsonify, request
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from werkzeug.security import generate_password_hash

from app.models import CuocHoiThoaiChatbot, NguoiDung, TokenXacThuc, VaiTro
from app.routes import auth as auth_routes
from app.routes.common import admin_required, current_user, error, success
from app.routes.performance import build_performance
from app.security import EMAIL_MAX, validate_email

bp = Blueprint("admin", __name__, url_prefix="/api/admin")

HO_TEN_MAX = 100


def _reason(message, status, reason):
    """Lỗi kèm mã máy (reason) để giao diện chọn đúng thông báo; vẫn giữ dạng {data, error}."""
    response = jsonify({"data": None, "error": message, "reason": reason})
    return response, status


def _active_admins_locked():
    admin_role = VaiTro.query.filter_by(ky_hieu="admin").first()
    if admin_role is None:
        return None, []
    admins = (
        NguoiDung.query.filter(NguoiDung.ma_vai_tro == admin_role.ma_vai_tro, NguoiDung.dang_hoat_dong.is_(True))
        .with_for_update()
        .all()
    )
    return admin_role, admins


def _is_active_admin(user, admin_role):
    return admin_role is not None and user.ma_vai_tro == admin_role.ma_vai_tro and user.dang_hoat_dong


@bp.get("/users")
@admin_required
def list_users():
    users = NguoiDung.query.order_by(NguoiDung.ma_nguoi_dung).all()
    return success([auth_routes._user_dict(u) for u in users])


@bp.get("/password-requests")
@admin_required
def list_password_requests():
    """Yêu cầu quên mật khẩu đang chờ (người dùng gửi từ trang Quên mật khẩu), mới nhất trước."""
    rows = (
        db.session.query(TokenXacThuc, NguoiDung)
        .join(NguoiDung, NguoiDung.ma_nguoi_dung == TokenXacThuc.ma_nguoi_dung)
        .filter(TokenXacThuc.loai == auth_routes.REQUEST_KIND, TokenXacThuc.da_dung_luc.is_(None))
        .order_by(TokenXacThuc.ngay_tao.desc())
        .all()
    )
    return success([
        {"ma_nguoi_dung": u.ma_nguoi_dung, "ten_dang_nhap": u.ten_dang_nhap, "email": u.email,
         "ngay_yeu_cau": r.ngay_tao.isoformat() if r.ngay_tao else None}
        for r, u in rows
    ])


@bp.post("/users/<int:user_id>/reset-password")
@admin_required
def reset_user_password(user_id):
    """Đặt mật khẩu của người dùng về mặc định (123456) và đóng các yêu cầu đang chờ của họ."""
    target = db.session.get(NguoiDung, user_id)
    if target is None:
        return error("Không tìm thấy người dùng", 404)
    target.mat_khau_bam = generate_password_hash(auth_routes.DEFAULT_RESET_PASSWORD)
    target.ngay_cap_nhat = auth_routes._now()
    TokenXacThuc.query.filter_by(ma_nguoi_dung=user_id, loai=auth_routes.REQUEST_KIND, da_dung_luc=None).update(
        {"da_dung_luc": auth_routes._now()})
    db.session.commit()
    return success({"ma_nguoi_dung": user_id, "password": auth_routes.DEFAULT_RESET_PASSWORD})


@bp.post("/users")
@admin_required
def create_user():
    payload = request.get_json(silent=True) or {}
    role_key = payload.get("vai_tro", "user")
    if role_key not in auth_routes.ROLES:
        return error("vai_tro phải là 'admin' hoặc 'user'", 400)
    data, err = auth_routes._validate_new_user(payload)
    if err is not None:
        return err
    role = VaiTro.query.filter_by(ky_hieu=role_key).first()
    if role is None:
        return error("Hệ thống chưa sẵn sàng", 503)
    user, duplicate = auth_routes._create_user(data, role, verified=True)
    if duplicate:
        return _reason("Tên đăng nhập hoặc email đã tồn tại", 409, "DUPLICATE")
    return success(auth_routes._user_dict(user), 201)


@bp.patch("/users/<int:user_id>")
@admin_required
def update_user(user_id):
    payload = request.get_json(silent=True) or {}
    fields = {k for k in ("vai_tro", "dang_hoat_dong", "ho_ten", "email") if k in payload}
    if not fields:
        return error("Cần ít nhất một trong: vai_tro, dang_hoat_dong, ho_ten, email", 400)

    new_role = payload.get("vai_tro")
    new_active = payload.get("dang_hoat_dong")
    if "vai_tro" in fields and new_role not in auth_routes.ROLES:
        return error("vai_tro phải là 'admin' hoặc 'user'", 400)
    if "dang_hoat_dong" in fields and not isinstance(new_active, bool):
        return error("dang_hoat_dong phải là true/false", 400)
    new_ho_ten = None
    if "ho_ten" in fields:
        raw = payload.get("ho_ten")
        if raw is not None and not isinstance(raw, str):
            return error("ho_ten phải là chuỗi", 400)
        new_ho_ten = (raw or "").strip() or None
        if new_ho_ten is not None and len(new_ho_ten) > HO_TEN_MAX:
            return error(f"Họ tên tối đa {HO_TEN_MAX} ký tự", 400)
    new_email = None
    if "email" in fields:
        raw = payload.get("email")
        new_email = raw.strip().lower() if isinstance(raw, str) else ""
        if not validate_email(new_email):
            return error(f"Email không hợp lệ (tối đa {EMAIL_MAX} ký tự)", 400)

    target = db.session.get(NguoiDung, user_id)
    if target is None:
        return error("Không tìm thấy người dùng", 404)

    if new_email is not None and new_email != target.email.lower():
        clash = NguoiDung.query.filter(func.lower(NguoiDung.email) == new_email, NguoiDung.ma_nguoi_dung != user_id).first()
        if clash is not None:
            return _reason("Email đã được dùng bởi tài khoản khác", 409, "EMAIL_TAKEN")

    if "vai_tro" in fields or "dang_hoat_dong" in fields:
        admin_role, admins = _active_admins_locked()
        loses_admin = _is_active_admin(target, admin_role) and (
            ("vai_tro" in fields and new_role != "admin") or ("dang_hoat_dong" in fields and new_active is False)
        )
        if loses_admin and not any(a.ma_nguoi_dung != target.ma_nguoi_dung for a in admins):
            db.session.rollback()
            return _reason("Không thể hạ quyền hoặc vô hiệu hóa quản trị viên hoạt động cuối cùng", 409, "LAST_ADMIN")
        if "vai_tro" in fields:
            role = VaiTro.query.filter_by(ky_hieu=new_role).first()
            if role is None:
                db.session.rollback()
                return error("Hệ thống chưa sẵn sàng", 503)
            target.ma_vai_tro = role.ma_vai_tro
        if "dang_hoat_dong" in fields:
            target.dang_hoat_dong = new_active

    if "ho_ten" in fields:
        target.ho_ten = new_ho_ten
    if new_email is not None:
        target.email = new_email
    target.ngay_cap_nhat = auth_routes._now()
    try:
        db.session.commit()
    except IntegrityError:  # race với một yêu cầu khác cùng đổi email
        db.session.rollback()
        return _reason("Email đã được dùng bởi tài khoản khác", 409, "EMAIL_TAKEN")
    return success(auth_routes._user_dict(target))


@bp.delete("/users/<int:user_id>")
@admin_required
def delete_user(user_id):
    actor = current_user()
    if actor is not None and actor.ma_nguoi_dung == user_id:
        return _reason("Không thể xóa chính tài khoản đang đăng nhập", 409, "SELF_DELETE")
    target = db.session.get(NguoiDung, user_id)
    if target is None:
        return error("Không tìm thấy người dùng", 404)

    admin_role, admins = _active_admins_locked()
    if _is_active_admin(target, admin_role) and not any(a.ma_nguoi_dung != target.ma_nguoi_dung for a in admins):
        db.session.rollback()
        return _reason("Không thể xóa quản trị viên hoạt động cuối cùng", 409, "LAST_ADMIN")

    related = db.session.query(func.count()).select_from(CuocHoiThoaiChatbot).filter(
        CuocHoiThoaiChatbot.ma_nguoi_dung == user_id).scalar()
    if related:
        db.session.rollback()
        return _reason(
            f"Tài khoản đã có {related} cuộc hội thoại chatbot liên quan nên không thể xóa. Hãy vô hiệu hóa tài khoản thay thế.",
            409, "HAS_RELATED_DATA")

    db.session.delete(target)
    try:
        db.session.commit()
    except IntegrityError:  # ràng buộc khóa ngoại khác mà ta chưa biết
        db.session.rollback()
        return _reason("Tài khoản có dữ liệu liên quan nên không thể xóa. Hãy vô hiệu hóa tài khoản thay thế.",
                       409, "HAS_RELATED_DATA")
    return success({"ma_nguoi_dung": user_id})


@bp.get("/models/performance")
@admin_required
def models_performance():
    payload, err = build_performance(request.args)
    return err if err is not None else success(payload)
