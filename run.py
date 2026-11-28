import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    # Chi dung cho phat trien cuc bo. Chay that: `waitress-serve secure_app:app` (xem AUTH_README.md).
    # Debugger Werkzeug cho phep thuc thi ma tu xa, nen mac dinh TAT va chi lang nghe 127.0.0.1.
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(host=os.getenv("FLASK_RUN_HOST", "127.0.0.1"), port=int(os.getenv("PORT", "5000")), debug=debug)
