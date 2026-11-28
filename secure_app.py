"""Cổng Flask có xác thực cho StockTrain (bọc App B = stocktrain_e02.api mà KHÔNG sửa nó).

Chạy thử (ví dụ cổng 5012, đặt trong shell; không sửa API_PORT trong .env):
    waitress-serve / python -m waitress --listen=127.0.0.1:5012 secure_app:app

Thứ tự nạp cấu hình:
  1. <root>/.env.auth  (chỉ khóa xác thực; override=False nên biến của shell thắng)
  2. stocktrain_e02.config (cùng nguồn kết nối CSDL với pipeline; nạp stocktrain_e02/.env)

Các blueprint /api/auth/*, /api/admin/* (chỉ admin) và /api/model-performance (chỉ đọc) được thêm vào App B. Các blueprint /api/co-phieu/* của App A (stocks, analysis,
training, predictions, evaluation) KHÔNG được đăng ký vì chưa có nơi nào gọi; riêng
POST /api/co-phieu/<ky_hieu>/cap-nhat (nằm trong stocks_bp, ghi gia_co_phieu) không được tồn tại ở đây.
"""
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env.auth", override=False)

from sqlalchemy.engine import URL  # noqa: E402

from stocktrain_e02 import config as e02_config  # noqa: E402  (cùng nguồn CSDL với pipeline)
from stocktrain_e02.api import app as application  # noqa: E402  (đối tượng App B, không sửa)

from app.security import init_security  # noqa: E402

log = logging.getLogger("secure_app")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

EXPECTED_DB_NAME = "klcn284"


def _database_url():
    kw = e02_config.db_kwargs()  # ném lỗi nếu thiếu DB_PASSWORD; không in giá trị
    db_name = kw["dbname"]
    log.info("secure_app nối CSDL: %s", db_name)  # chỉ tên CSDL
    if db_name != EXPECTED_DB_NAME:
        log.error("Tên CSDL '%s' khác '%s'. Dừng.", db_name, EXPECTED_DB_NAME)
        sys.exit(f"secure_app: CSDL phải là {EXPECTED_DB_NAME}")
    return URL.create(
        "postgresql+psycopg2",
        username=kw["user"],
        password=kw["password"],
        host=kw["host"],
        port=kw["port"],
        database=kw["dbname"],
    )


def _build():
    application.config["SQLALCHEMY_DATABASE_URI"] = _database_url()
    application.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
    init_security(application)  # thiếu/ngắn JWT_SECRET_KEY -> RuntimeError, từ chối khởi động

    from app import models  # noqa: F401
    from app.routes.admin import bp as admin_bp
    from app.routes.auth import bp as auth_bp
    from app.routes.performance import bp as performance_bp

    application.register_blueprint(auth_bp)
    application.register_blueprint(admin_bp)  # /api/admin/*: admin only
    application.register_blueprint(performance_bp)  # /api/model-performance: any signed-in user, read-only
    return application


_build()
app = application  # waitress: secure_app:app
