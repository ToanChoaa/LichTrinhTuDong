import os

from flask import Flask, jsonify

from app.config import Config, build_database_url
from app.extensions import cors, db, migrate


def _allowed_origins():
    raw = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:3000")
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    if not origins or "*" in origins:
        raise RuntimeError("ALLOWED_ORIGINS phải liệt kê origin cụ thể, không dùng '*' khi bật credentials")
    return origins


def create_app(config_class=Config, settings=None):
    """App A chạy độc lập (run.py). secure_app.py dùng init_security trực tiếp trên App B."""
    from app.security import init_security

    app = Flask(__name__)
    app.config.from_object(config_class)
    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        app.config["SQLALCHEMY_DATABASE_URI"] = build_database_url()

    cors.init_app(
        app,
        resources={r"/api/*": {"origins": _allowed_origins()}},
        supports_credentials=True,
        allow_headers=["Content-Type", "X-Requested-With"],
    )
    init_security(app, settings)  # db.init_app + jwt.init_app + guard mặc định bắt đăng nhập
    migrate.init_app(app, db)

    # Import models để Flask-Migrate nhìn thấy metadata.
    from app import models  # noqa: F401
    from app.routes.analysis import bp as analysis_bp
    from app.routes.admin import bp as admin_bp
    from app.routes.auth import bp as auth_bp
    from app.routes.evaluation import bp as evaluation_bp
    from app.routes.performance import bp as performance_bp
    from app.routes.predictions import bp as predictions_bp
    from app.routes.stocks import bp as stocks_bp
    from app.routes.training import bp as training_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(performance_bp)
    app.register_blueprint(stocks_bp)
    app.register_blueprint(analysis_bp)
    app.register_blueprint(training_bp)
    app.register_blueprint(predictions_bp)
    app.register_blueprint(evaluation_bp)

    @app.get("/api/health")
    def health():
        return jsonify({"data": "ok", "error": None})

    return app
