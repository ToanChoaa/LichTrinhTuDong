# G2a — Hướng dẫn kiểm toán giá PostgreSQL (chỉ đọc)

## Phạm vi và an toàn

- Dùng `audit_e10_prices_g2a.py` như một script kiểm toán độc lập, **không phải module suy luận E10**.
- Mọi câu lệnh gửi tới PostgreSQL đều là `SELECT`. Kết nối được đặt `READ ONLY` + `REPEATABLE READ`; sau khi truy vấn script `ROLLBACK` để đóng snapshot, không ghi/đổi bảng, không chạy migration, không chạy pipeline E02/E10.
- Script chỉ ghi **hai báo cáo trên máy người chạy** (`.json` đầy đủ và `.md` tóm tắt) trong `--output-dir`; không đưa vào Task Scheduler.
- Xác minh artifact bằng SHA-256 được ghim: `dacd7e4dc0bbb0d67100060492c0386f3c2e05fa7ab9ad1bdc1d78f4666918ac`, và `.sha256` cùng tên.

## 1. Chuẩn bị

1. Sao chép `audit_e10_prices_g2a.py` vào `Desktop\LichTrinhTuDong\stocktrain_e02\` (cùng cấp `config.py`, **không sửa** file khác).
2. Đảm bảo `stocktrain_e02/config.py` và cấu hình kết nối `.env` hiện có hoạt động. Chương trình chỉ sử dụng `config.connection()` để đọc bảng `public.co_phieu`, `public.gia_co_phieu`; cần thư viện `psycopg2`, `python-dotenv` như E02.
3. Để artifact `e10_har_artifact_v0.json` và `e10_har_artifact_v0.json.sha256` **cạnh nhau** tại một thư mục do bạn chọn. Không sửa nội dung artifact.
4. Không gửi nội dung `.env`, mật khẩu, DSN hoặc token cho người khác.

## 2. Chạy trên Windows PowerShell

Mở PowerShell, di chuyển vào **thư mục cha của** `stocktrain_e02` (điều chỉnh nếu Desktop nằm trong OneDrive):

```powershell
cd "$env:USERPROFILE\Desktop\LichTrinhTuDong"
```

Thay đường dẫn trong `--artifact` bằng **đường dẫn thực tế tới JSON** của bạn:

```powershell
python -B -m stocktrain_e02.audit_e10_prices_g2a `
  --artifact "$env:USERPROFILE\Downloads\e10_har_artifact_v0.json" `
  --output-dir "$env:USERPROFILE\Desktop\G2a_E10_Reports" `
  --start 2019-09-16 `
  --end 2026-09-11 `
  --expected-sessions 1745 `
  --close-atol 1e-8
```

> `-B` tránh tạo cache `.pyc` trong thư mục code khi chạy. Chương trình **không gọi** `daily_pipeline`, `backfill_history` hay `migrate`.

Nếu hệ thống dùng virtual environment cho E02, dùng đúng Python của môi trường đó thay cho `python`. Để kiểm tra các tham số (không kết nối DB):

```powershell
python -B -m stocktrain_e02.audit_e10_prices_g2a --help
```

## 3. Hai file kết quả

Trong `G2a_E10_Reports` sẽ có:

- `G2a_E10_Price_Audit_YYYYMMDD_HHMMSS.md`: bảng tóm tắt mỗi mã, thống kê 1745 phiên, nguồn giá, stale heuristic, 10 parity vectors, khoảng trống chung và từng mã.
- `G2a_E10_Price_Audit_YYYYMMDD_HHMMSS.json`: dữ liệu chi tiết **toàn bộ** ngày thiếu, Close sai, chênh lệch giá và danh sách khoảng trống; dùng để xem nguyên nhân khi báo cáo Markdown tóm tắt quá dài.

Script kiểm tra 5 mã FPT/HPG/VCB/VNM/SSI; mỗi mã 2 cửa sổ parity (`2024-12-17`, `2025-05-27`), 61 Close/cửa sổ = **610 phép đối chiếu**. Trước khi kết nối DB, script xác nhận cấu trúc và SHA-256 artifact. Không tự nhân/chia giá để làm khớp. Mỗi báo cáo ghi cả SHA-256 của script v2 đang chạy; phần tính log-return, RV và dự báo kiểm toán chỉ dùng thư viện chuẩn Python, không dùng NumPy/pandas.

**1745** là mốc *do bạn yêu cầu* trong đoạn `2019-09-16..2026-09-11`; chưa phải số phiên được xác nhận bởi lịch sở giao dịch. `1745_rows_per_symbol=PASS` chỉ nghĩa là khớp mốc này.

### Đọc trạng thái parity v2

- **`PRICE_EXACT`**: đủ 61 ngày, không có ngày DB lạ xen giữa, và cả 61 Close khớp trực tiếp trong `close_atol=1e-8`; đây là kiểm tra **Close tuyệt đối**.
- **`SCALED_CONSTANT_RETURNS_MATCH`**: Close không khớp tuyệt đối nhưng tỷ lệ DB/artifact gần như không đổi (`ratio_max - ratio_min <= 1e-9 × ratio_max`), đồng thời `rv5/rv20/rv60`, `pred_log` và `vol_daily` khớp trong `1e-8`. Đây là **REVIEW (đơn vị/hệ số giá khác nhưng log-return khớp)**, **không phải PASS tuyệt đối và không tự coi là dữ liệu lỗi**; cần xác nhận nguồn và đơn vị giá trước G2.
- **`FAIL`**: thiếu/thừa ngày, giá không hợp lệ hoặc dữ liệu không thuộc hai tình huống trên; xem JSON để xác định nguyên nhân.

`ratio_min` và `ratio_max` là giá trị nhỏ nhất/lớn nhất của **DB Close chia cho artifact Close** qua 61 điểm (ví dụ cùng xấp xỉ 1000 nghĩa là DB có thể khác đơn vị). Script **không dùng tỷ lệ này để scale/adjust/sửa giá**. `parity_close_exact_10_windows` chỉ đạt khi 10/10 cửa sổ khớp Close tuyệt đối; `parity_features_10_windows` xét riêng RV và dự báo. Nếu xuất hiện REVIEW hoặc FAIL, Markdown chỉ in **3 dòng ví dụ** cho cửa sổ đầu tiên bị ảnh hưởng; xem JSON để có các chi tiết còn lại.

## 4. Khoảng trống 5 và 6 ngày

Các cặp `2026-04-29 → 2026-05-04` và `2026-08-28 → 2026-09-03` được kiểm tra riêng cho **từng mã**. Số 5 và 6 là **chênh lệch ngày lịch**, không phải số phiên bị thiếu.

Script đánh dấu khoảng trống chung của cả 5 mã là *nghi vấn kỳ nghỉ chung* và khoảng trống chỉ một vài mã là *nghi vấn dữ liệu thiếu*. Chưa có lịch giao dịch chính thức của sàn trong script, vì vậy **không tự kết luận ngày lễ là lỗi**. Đối chiếu lịch HOSE/HNX để đưa ra kết luận cuối cùng.

## 5. Diễn giải và điều kiện dừng

- `parity_close_exact_10_windows=PASS` nghĩa là 610/610 Close khớp trực tiếp trong `1e-8` và không có ngày lạ; `parity_features_10_windows=PASS` nghĩa là 10 cửa sổ khớp RV và dự báo. Một cửa sổ REVIEW có thể đạt kiểm tra feature nhưng **không** đạt kiểm tra Close tuyệt đối. Các kiểm tra này không tự chứng minh giá mới nhất đồng nhất với nghiên cứu.
- Sai ngày, khác Close, nguồn `nguon` không đồng nhất, số phiên khác 1745, Close không hợp lệ, hoặc ngày chỉ có ở một vài mã đều cần phân tích trước G2.
- `age_weekdays_from_latest` chỉ đếm thứ Hai–thứ Sáu, chưa theo lịch nghỉ sàn.
- Script tạo báo cáo ngay cả khi dữ liệu **FAIL/REVIEW**, để bạn có bằng chứng kiểm tra; nó chỉ trả exit code 2 khi không thể hoàn tất kiểm toán.
- **Không bắt đầu G2**, không bật E10 và không sửa DB cho tới khi bạn duyệt báo cáo G2a.

## 6. Khi gặp lỗi

- `FileNotFoundError`: kiểm tra `--artifact` và file `.sha256` cùng thư mục.
- `ValueError` về SHA-256: dừng; không chỉnh nội dung artifact để “cho khớp”.
- `ModuleNotFoundError`: chạy đúng Python của E02 và xác minh `psycopg2`/`python-dotenv` đã được cài.
- `OperationalError` hoặc `RuntimeError`: kiểm tra `.env` hiện có, dịch vụ PostgreSQL đang chạy và quyền `SELECT`; nếu có sẽ in lớp lỗi, `pgcode` và thông điệp `diag.message_primary` đã che thông tin định danh; không in `str(exc)` thô, mật khẩu/DSN.
- Nếu không tìm thấy module `stocktrain_e02`: chạy trong thư mục **cha** như hướng dẫn, không đứng bên trong `stocktrain_e02`.

Sau khi chạy, gửi lại hai báo cáo `.md` và `.json` (đọc lướt dữ liệu nếu cần) để kiểm tra trước G2. Không gửi `.env`.
