# API endpoints — CNTT-KLCN284

Base URL: `http://127.0.0.1:5000`

## Health

* `GET /api/health`

## Auth

* `POST /api/auth/register`
* `POST /api/auth/login`
* `POST /api/auth/change-password` — Bearer JWT
* `GET /api/auth/me` — Bearer JWT
* `POST /api/auth/logout` — Bearer JWT

### Body đăng ký

```json
{
  "ten\\\_dang\\\_nhap": "quynh",
  "email": "quynh@example.com",
  "password": "123456",
  "ho\\\_ten": "Chung Nha Quynh"
}
```

### Body đăng nhập

```json
{
  "ten\\\_dang\\\_nhap": "quynh",
  "password": "123456"
}
```

## CN01 — Quản lý dữ liệu cổ phiếu

* `GET /api/co-phieu/`
* `GET /api/co-phieu/VNM/gia?from=2026-01-01\\\&to=2026-10-01`
* `POST /api/co-phieu/VNM/cap-nhat` — Bearer JWT của admin

## CN02 — Phân tích

* `GET /api/co-phieu/VNM/chi-bao?from=2026-01-01\\\&to=2026-10-01`
* `GET /api/co-phieu/VNM/thong-ke?so\\\_phien=30`

## CN03 — Huấn luyện

* `GET /api/co-phieu/VNM/mo-hinh/`
* `GET /api/co-phieu/VNM/mo-hinh/1/chi-so`

## CN04 — Dự báo

* `GET /api/co-phieu/VNM/du-bao/moi-nhat`
* `GET /api/co-phieu/VNM/tin-hieu?so\\\_ngay=7`

## CN05 — Đánh giá

* `GET /api/co-phieu/VNM/backtest`
* `GET /api/co-phieu/VNM/so-sanh`

## Cách chạy

```bash
python -m venv .venv
.venv\\\\\\\\Scripts\\\\\\\\activate
pip install -r requirements.txt
copy .env.example .env
python run.py
```

