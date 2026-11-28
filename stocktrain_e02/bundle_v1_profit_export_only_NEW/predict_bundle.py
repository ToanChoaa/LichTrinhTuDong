"""Standalone inference helper for StockTrain bundle_v1.

Dependencies: numpy, pandas, joblib, ta, scikit-learn; tensorflow only for LSTM.
The module does not import or depend on the training notebook.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from datetime import date
from typing import Dict, Any

import joblib
import numpy as np
import pandas as pd
from ta.trend import SMAIndicator, EMAIndicator, MACD
from ta.momentum import RSIIndicator, StochasticOscillator
from ta.volatility import BollingerBands, AverageTrueRange
from ta.volume import OnBalanceVolumeIndicator, MFIIndicator

MODEL_NAMES = ['LinearRegression', 'RandomForest', 'XGBoost', 'SVM (SVR)', 'LSTM']
F1_SLOPE_K = 5
F1_OBV_Z_WINDOW = 20
VOL_WINDOW = 20


def _safe_token(x: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(x))


def _bundle_root() -> Path:
    env = os.getenv('STOCKTRAIN_BUNDLE_ROOT')
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve().parent
    if (here / 'manifest.json').exists():
        return here
    return here / 'bundle_v1'


def _read_json(path: Path) -> dict:
    with path.open('r', encoding='utf-8') as f:
        return json.load(f)


def _normalize_price_df(price_df: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(price_df, pd.DataFrame):
        raise TypeError('price_df phải là pandas.DataFrame.')
    df = price_df.copy()
    rename = {c: str(c).strip().title() for c in df.columns}
    df = df.rename(columns=rename)
    if 'Date' in df.columns:
        df['Date'] = pd.to_datetime(df['Date'])
        df = df.set_index('Date')
    if not isinstance(df.index, pd.DatetimeIndex):
        try:
            df.index = pd.to_datetime(df.index)
        except Exception as e:
            raise ValueError('price_df cần DatetimeIndex hoặc cột Date.') from e
    need = ['Open', 'High', 'Low', 'Close', 'Volume']
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise ValueError(f'price_df thiếu cột bắt buộc: {missing}')
    df = df[need].sort_index()
    df = df[~df.index.duplicated(keep='last')]
    for c in need:
        df[c] = pd.to_numeric(df[c], errors='coerce')
    return df.dropna(subset=need)


def _rolling_zscore(s: pd.Series, window: int) -> pd.Series:
    mu = s.rolling(window).mean()
    sd = s.rolling(window).std().replace(0, np.nan)
    return (s - mu) / sd


def _build_f1_inference(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Same F1 feature definitions as the notebook, but without future target."""
    df = raw_df.copy()
    close, high, low, vol = df['Close'], df['High'], df['Low'], df['Volume']
    sma20 = SMAIndicator(close, 20).sma_indicator()
    sma50 = SMAIndicator(close, 50).sma_indicator()
    ema20 = EMAIndicator(close, 20).ema_indicator()
    macd_obj = MACD(close)
    macd = macd_obj.macd()
    macd_sig = macd_obj.macd_signal()
    atr = AverageTrueRange(high, low, close, 14).average_true_range()
    obv = OnBalanceVolumeIndicator(close, vol).on_balance_volume()

    df['Price_vs_SMA20'] = close / sma20 - 1
    df['Price_vs_SMA50'] = close / sma50 - 1
    df['SMA20_slope_pct'] = sma20 / sma20.shift(F1_SLOPE_K) - 1
    df['EMA20_slope_pct'] = ema20 / ema20.shift(F1_SLOPE_K) - 1
    df['Return_1'] = close.pct_change(1)
    df['Return_5'] = close.pct_change(5)
    df['Return_20'] = close.pct_change(20)
    logret = np.log(close / close.shift(1))
    df['Volatility_20'] = logret.rolling(20).std()
    df['ATR_pct'] = atr / close
    df['RSI_14'] = RSIIndicator(close, 14).rsi()
    df['MACD_pct'] = macd / close
    df['MACD_signal_pct'] = macd_sig / close
    df['MACD_diff_pct'] = (macd - macd_sig) / close
    bb = BollingerBands(close, 20)
    df['BB_width'] = bb.bollinger_wband()
    df['BB_pband'] = bb.bollinger_pband()
    df['OBV_z'] = _rolling_zscore(obv, F1_OBV_Z_WINDOW)
    df['Volume_ratio'] = vol / vol.rolling(20).mean()
    df['MFI_14'] = MFIIndicator(high, low, close, vol, 14).money_flow_index()
    df['Stoch_K'] = StochasticOscillator(high, low, close).stoch()
    return df.replace([np.inf, -np.inf], np.nan)


def _base_result(config: dict, warnings: list[str]) -> dict:
    return {
        'predicted_return': None,
        'trend': 'HOLD',
        'signal_strength': 0.0,
        'risk': {
            'Volatility_20': None,
            'historical_percentile': None,
            'notice': 'Chỉ báo biến động mô tả, chưa phải mô hình dự báo rủi ro.',
        },
        'model_version': config.get('experiment_id'),
        'trained_until': config.get('trained_until'),
        'warnings': warnings,
    }


def _business_days_old(ts: pd.Timestamp) -> int:
    last = np.datetime64(pd.Timestamp(ts).date(), 'D')
    today = np.datetime64(date.today(), 'D')
    if last >= today:
        return 0
    return int(np.busday_count(last, today))


def predict(symbol: str, model_name: str, price_df: pd.DataFrame) -> Dict[str, Any]:
    """Predict 5-day return using one exported model.

    Returns predicted_return, trend, signal_strength, descriptive volatility risk,
    model_version, trained_until, and warnings.
    """
    root = _bundle_root()
    model_dir = root / str(symbol).upper() / 'H5' / _safe_token(model_name)
    config_path = model_dir / 'config.json'
    features_path = model_dir / 'features.json'
    if not config_path.exists() or not features_path.exists():
        raise FileNotFoundError(f'Không tìm thấy bundle cho {symbol}/{model_name}: {model_dir}')
    config = _read_json(config_path)
    feat_meta = _read_json(features_path)
    warnings: list[str] = []
    result = _base_result(config, warnings)

    raw = _normalize_price_df(price_df)
    if raw.empty:
        warnings.append('Không có dòng giá hợp lệ.')
        return result
    age = _business_days_old(raw.index[-1])
    if age > 5:
        warnings.append(f'Dữ liệu giá cũ khoảng {age} ngày giao dịch (xấp xỉ business-day), vượt ngưỡng 5 ngày.')

    if len(raw) < 55:
        warnings.append('Không đủ số dòng lịch sử cho các rolling window F1 (cần khoảng >=55 dòng).')
        return result

    ff = _build_f1_inference(raw)
    features = list(feat_meta['features'])
    valid = ff.dropna(subset=features)
    if valid.empty:
        warnings.append('Không đủ số dòng lịch sử để tạo đầy đủ feature sau rolling windows.')
        return result

    look_back = int(feat_meta.get('look_back', 1))
    # ML-14: luc train, cua so X[i-look_back:i] ket thuc o ngay i-1 (nhan o dong i), nen can look_back+1 dong.
    if model_name == 'LSTM' and len(valid) < look_back + 1:
        warnings.append(f'Không đủ lịch sử cho look_back={look_back}+1; hiện chỉ có {len(valid)} dòng feature hợp lệ.')
        return result

    current = valid.iloc[-1]
    means = feat_meta.get('train_feature_mean', {})
    stds = feat_meta.get('train_feature_std', {})
    extreme = []
    for f in features:
        sd = float(stds.get(f, np.nan))
        mu = float(means.get(f, np.nan))
        if np.isfinite(sd) and sd > 0 and np.isfinite(mu):
            z = (float(current[f]) - mu) / sd
            if abs(z) > 4:
                extreme.append(f'{f}={z:+.1f}σ')
    if extreme:
        warnings.append('Feature ngoài phân phối train (|z|>4): ' + ', '.join(extreme))

    vol_series = ff['Volatility_20'].dropna()
    current_vol = float(vol_series.iloc[-1]) if len(vol_series) else np.nan
    past_vol = vol_series.iloc[:-1]
    percentile = float(np.mean(past_vol <= current_vol) * 100.0) if len(past_vol) else np.nan
    result['risk'] = {
        'Volatility_20': current_vol if np.isfinite(current_vol) else None,
        'historical_percentile': percentile if np.isfinite(percentile) else None,
        'notice': 'Chỉ báo biến động mô tả, chưa phải mô hình dự báo rủi ro; phân vị chỉ dùng lịch sử trước điểm hiện tại trong price_df.',
    }

    scaler_x = joblib.load(model_dir / 'scaler_X.joblib')
    scaler_y = joblib.load(model_dir / 'scaler_y.joblib')
    if model_name == 'LSTM':
        import tensorflow as tf
        model = tf.keras.models.load_model(model_dir / config.get('model_file', 'model.keras'))
        Xraw = valid[features].iloc[-look_back - 1:-1].values  # ML-14: khop cua so luc train (ket thuc ngay i-1)
        X = scaler_x.transform(Xraw).astype(np.float32)[None, :, :]
        pred_scaled = float(model.predict(X, verbose=0).reshape(-1)[0])
    elif model_name == 'XGBoost':
        # UBJ is XGBoost's stable model format (no cross-OS pickle restore).
        # Keep the exact scaler and F1 feature pipeline from the original bundle.
        import xgboost as xgb
        ubj = model_dir / 'model.ubj'
        if not ubj.is_file():
            raise FileNotFoundError(f'Thieu XGBoost UBJ: {ubj}. Chuyen 5 model tren Colab truoc khi su dung.')
        model = xgb.XGBRegressor()
        model.load_model(str(ubj))
        Xraw = valid[features].iloc[[-1]].values
        X = scaler_x.transform(Xraw)
        pred_scaled = float(np.asarray(model.predict(X)).reshape(-1)[0])
    else:
        model = joblib.load(model_dir / config.get('model_file', 'model.joblib'))
        Xraw = valid[features].iloc[[-1]].values
        X = scaler_x.transform(Xraw)
        pred_scaled = float(np.asarray(model.predict(X)).reshape(-1)[0])

    target_native = float(scaler_y.inverse_transform(np.array([[pred_scaled]], dtype=float))[0, 0])
    if config.get('target_mode') == 'T1_vol_scaled':
        floor = float(config.get('vol_floor', 1e-4))
        horizon = int(config.get('horizon', 5))
        v = max(current_vol, floor) if np.isfinite(current_vol) else floor
        predicted_return = target_native * v * np.sqrt(horizon)
    else:
        predicted_return = target_native

    buy = float(config['threshold_buy'])
    sell = float(config['threshold_sell'])
    if predicted_return > buy:
        trend = 'UP'
    elif predicted_return < sell:
        trend = 'DOWN'
    else:
        trend = 'HOLD'
    scale = max(abs(buy), abs(sell), 1e-12)
    strength = float(np.clip(abs(predicted_return) / scale, 0.0, 1.0))

    manifest_path = root / 'manifest.json'
    if manifest_path.exists():
        manifest = _read_json(manifest_path)
        version = manifest.get('bundle_version', config.get('experiment_id'))
    else:
        version = config.get('experiment_id')
    result.update({
        'predicted_return': float(predicted_return),
        'trend': trend,
        'signal_strength': strength,
        'model_version': version,
        'trained_until': config.get('trained_until'),
        'warnings': warnings,
    })
    return result


def predict_all(symbol: str, price_df: pd.DataFrame) -> Dict[str, Dict[str, Any]]:
    """Return predictions of all five models for side-by-side web comparison."""
    return {name: predict(symbol, name, price_df) for name in MODEL_NAMES}


__all__ = ['predict', 'predict_all', 'MODEL_NAMES']
