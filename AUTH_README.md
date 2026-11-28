# Xác thực StockTrain (secure_app)

Đường dẫn trong tài liệu này viết theo `<root>` (thư mục chứa `app/`, `stocktrain_e02/`, `secure_app.py`).

## Kiến trúc
- **Flask quyết định quyền.** Express chỉ chuyển tiếp cookie và header CSRF.
- `secure_app.py` bọc đối tượng Flask của `stocktrain_e02.api` (không sửa nó), thêm JWT cookie, `before_request`
  mặc định bắt đăng nhập, và blueprint `/api/auth/*`. Các blueprint `/api/co-phieu/*` của App A (stocks, analysis,
  training, predictions, evaluation) **không** được đăng ký (chưa có nơi nào gọi); `POST /api/co-phieu/<ky_hieu>/cap-nhat`
  không tồn tại trong secure_app.
- Cấu hình xác thực: `<root>/.env.auth` (xem `.env.auth.example`). Kết nối CSDL lấy từ `stocktrain_e02.config`
  (cùng nguồn với pipeline); khởi động dừng nếu tên CSDL khác `klcn284`.

## Cookie, CSRF, rate limit
- Cookie `access_token_cookie`: HttpOnly, SameSite=Lax, `Secure` theo `AUTH_COOKIE_SECURE`. Cookie có Max-Age khoảng 1 năm (không phải session cookie); token JWT bên trong chỉ sống 60 phút, nên sau 60 phút trình duyệt vẫn gửi cookie nhưng Flask trả 401.
- Mọi `POST/PUT/PATCH/DELETE` cần header `X-Requested-With: StockTrain` (kể cả login/logout/register), thiếu thì 403.
- Đăng nhập sai: 5 lần / 15 phút theo (tên đăng nhập + IP), trần 20 lần / 15 phút theo IP; đăng ký 5 lần / giờ theo IP.
  **Giới hạn:** bộ đếm nằm trong bộ nhớ của một tiến trình, mất khi khởi động lại, không chia sẻ giữa nhiều worker.
- Chỉ tin `X-Forwarded-For` khi kết nối đến từ `127.0.0.1`/`::1` (Express).
- **Môi trường dev:** trình duyệt đi qua proxy Vite rồi Express, và Vite không gửi `X-Forwarded-For`, nên mọi máy đều hiện
  là `127.0.0.1`. Giới hạn theo IP vì thế không phân biệt máy (trần 20 lần/15 phút tính chung). Giới hạn theo
  (tên đăng nhập + IP) vẫn hoạt động đúng cho từng tên đăng nhập.
- Đăng xuất = xóa cookie. **Không thu hồi token phía máy chủ:** token bị đánh cắp dùng được đến khi hết hạn;
  khóa tài khoản thì có hiệu lực ngay (mỗi request tra CSDL). Đổi mật khẩu không vô hiệu hóa token cũ.

## Route (Flask)
| Nhóm | Route |
|---|---|
| Công khai | `GET /api/health`, `POST /api/auth/login`, `/register`, `/logout` |
| Đăng nhập | `GET /api/auth/me`, `POST /api/auth/change-password`, toàn bộ route còn lại |
| Admin | `GET/POST /api/auth/users`, `PATCH /api/auth/users/<id>` |

Mở rộng allowlist: `AUTH_PUBLIC_PATHS_EXTRA` (miễn đăng nhập) hoặc `AUTH_EXTERNAL_PREFIXES` (webhook tự xác thực
bằng khóa riêng, miễn cả đăng nhập lẫn CSRF).

## Chạy thử trên cổng 5012
```powershell
$L = "$env:USERPROFILE\Desktop\LichTrinhTuDong"; Set-Location $L
$env:DB_NAME='klcn284'; $env:PYTHONPATH="$L\_deploy_libs"; $env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONUTF8='1'
& "$L\.venv-1\Scripts\python.exe" -m waitress --listen=127.0.0.1:5012 secure_app:app
```
Express trỏ sang cổng thử: đặt `STOCKTRAIN_API_URL=http://127.0.0.1:5012/api` trong shell trước `npm start`.
Khi dùng thật, trỏ về cổng chính thức của secure_app.

## Seed (dry-run mặc định)
```powershell
& "$L\.venv-1\Scripts\python.exe" scripts\seed_auth.py --admin-email <email>                       # dry-run
& "$L\.venv-1\Scripts\python.exe" scripts\seed_auth.py --admin-email <email> --apply --confirm-backup  # ghi thật, sau khi đã sao lưu klcn284
```
Mật khẩu admin: biến `AUTH_SEED_ADMIN_PASSWORD` hoặc nhập khi script hỏi. Không được in ra.

## Test
```powershell
& "$L\.venv-1\Scripts\python.exe" -B -m unittest discover -s tests_auth -t . -v
```
Test dùng SQLite trong bộ nhớ (2 bảng), không kết nối klcn284.
