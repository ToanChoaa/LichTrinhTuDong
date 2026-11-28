"""Cấu hình cho Flask App A (run.py).

Không còn giá trị mặc định cho chuỗi kết nối CSDL hay khóa JWT trong mã:
- Kết nối CSDL lấy từ stocktrain_e02.config.db_kwargs() (cùng nguồn với pipeline).
- Khóa JWT và các tham số xác thực lấy từ biến môi trường (xem app/security.py).
"""


class Config:
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    JSON_SORT_KEYS = False


def build_database_url():
    """Dựng đối tượng URL SQLAlchemy từ cấu hình của pipeline (không tạo chuỗi chứa mật khẩu)."""
    from sqlalchemy.engine import URL

    from stocktrain_e02 import config as e02_config

    kw = e02_config.db_kwargs()
    return URL.create(
        "postgresql+psycopg2",
        username=kw["user"],
        password=kw["password"],
        host=kw["host"],
        port=kw["port"],
        database=kw["dbname"],
    )
