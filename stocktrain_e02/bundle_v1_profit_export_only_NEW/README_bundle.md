# bundle_v1 cho web

Experiment: `E02_H5_F1_T0_S0_SEED42`. Horizon duy nhất: 5 ngày.

## Cấu trúc
`manifest.json` ở gốc; mỗi model nằm tại `{symbol}/H5/{model_name}/` gồm model, scaler_X, scaler_y, features.json, config.json, metrics.json.

## Gọi dự báo
Đặt `predict_bundle.py` cạnh thư mục `bundle_v1`, sau đó: `from predict_bundle import predict, predict_all`; gọi `predict("FPT", "RandomForest", price_df)` hoặc `predict_all("FPT", price_df)`. `price_df` cần OHLCV theo ngày.

## Warnings
Hàm cảnh báo khi dữ liệu cuối cũ quá 5 ngày giao dịch (xấp xỉ bằng business-day), khi feature hiện tại có |z|>4 so với mean/std TRAIN, hoặc khi không đủ lịch sử cho rolling/look_back.

## Giới hạn
Chỉ horizon 5 ngày; chưa có ensemble; `risk` chỉ là chỉ báo biến động mô tả (Volatility_20 + phân vị lịch sử quá khứ), không phải mô hình dự báo rủi ro; model chỉ được huấn luyện đến `trained_until`. Reliability notice: Kết quả backtest cho thấy chưa đủ bằng chứng thống kê về alpha, R² nhiều trường hợp âm; đây không phải khuyến nghị đầu tư.
