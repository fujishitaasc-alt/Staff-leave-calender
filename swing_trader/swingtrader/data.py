"""価格データ取得（yfinance）とキャッシュ。オフライン検証用の合成データも提供。"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import numpy as np
import pandas as pd

CACHE_DIR = Path(__file__).resolve().parent.parent / "data_cache"

# yfinance の足ごとの取得上限（期間）
INTERVAL_PERIOD = {
    "5m": "60d",
    "15m": "60d",
    "30m": "60d",
    "1h": "730d",
    "4h": "730d",  # 1h を取得してリサンプル
    "1d": "5y",
    "1wk": "10y",
}
INTRADAY = {"5m", "15m", "30m", "1h", "4h"}
# 足ごとのキャッシュ有効期間（秒）
CACHE_TTL = {"5m": 120, "15m": 300, "30m": 600, "1h": 900, "4h": 900, "1d": 3600, "1wk": 6 * 3600}

OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def repair_splits(df: pd.DataFrame) -> pd.DataFrame:
    """Yahoo の株式分割の調整漏れ（1日で 1/10・10倍などに飛ぶ）を補正する。
    前日比が整数倍（2〜50倍、誤差8%以内）で動いた日より前の価格をその倍率で割る。
    一時的な誤り（数日だけ 1/10 になって戻る）も前から順に処理すれば元に戻る。"""
    if len(df) < 2:
        return df
    df = df.astype({c: float for c in ["Open", "High", "Low", "Close", "Volume"]})
    cols = ["Open", "High", "Low", "Close"]
    close = df["Close"].to_numpy(dtype=float, copy=True)
    for i in range(1, len(df)):
        prev, cur = close[i - 1], close[i]
        if prev <= 0 or cur <= 0:
            continue
        r = prev / cur if cur < prev else cur / prev
        if r < 1.9:
            continue
        k = round(r)
        if k < 2 or k > 50 or abs(r / k - 1) > 0.08:
            continue
        f = k if cur < prev else 1 / k      # 前の期間を f で割る
        df.iloc[:i, [df.columns.get_loc(c) for c in cols]] = df.iloc[:i][cols].to_numpy() / f
        df.iloc[:i, df.columns.get_loc("Volume")] = df.iloc[:i]["Volume"].to_numpy() * f
        close[:i] /= f
    return df


def _clean(df: pd.DataFrame, interval: str = "1d") -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=OHLCV)
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    df = df[[c for c in OHLCV if c in df.columns]].copy()
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df["Volume"] = df["Volume"].fillna(0)
    df = repair_splits(df)
    if interval in ("1d", "1wk") and isinstance(df.index, pd.DatetimeIndex):
        # 日足・週足は取引所ローカルの日付（タイムゾーンなし）に揃える。日米混在でも日付で突き合わせできる
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df.index = df.index.normalize()
        df = df[~df.index.duplicated(keep="last")]
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """OHLCV を上位足へ変換（例: '4h', 'W-FRI'）。"""
    out = df.resample(rule, label="left", closed="left").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    )
    return out.dropna(subset=["Close"])


class YFinanceProvider:
    """yfinance からの取得。ディスクキャッシュで API 呼び出しを抑える。"""

    def __init__(self, cache: bool = True, auto_adjust: bool = True):
        self.cache = cache
        self.auto_adjust = auto_adjust
        CACHE_DIR.mkdir(exist_ok=True)

    def _cache_path(self, key: str) -> Path:
        return CACHE_DIR / (hashlib.md5(key.encode()).hexdigest() + ".pkl")

    def _load_cache(self, key: str, ttl: int) -> pd.DataFrame | None:
        p = self._cache_path(key)
        if self.cache and p.exists() and time.time() - p.stat().st_mtime < ttl:
            try:
                return pd.read_pickle(p)
            except Exception:  # 壊れたキャッシュは無視
                return None
        return None

    def _save_cache(self, key: str, df: pd.DataFrame) -> None:
        if self.cache and not df.empty:
            df.to_pickle(self._cache_path(key))

    def history(self, ticker: str, interval: str = "1d", period: str | None = None,
                start: str | None = None, end: str | None = None) -> pd.DataFrame:
        import yfinance as yf

        src_interval = "1h" if interval == "4h" else interval
        if start is None and period is None:
            period = INTERVAL_PERIOD.get(interval, "2y")
        key = f"{ticker}|{src_interval}|{period}|{start}|{end}|{self.auto_adjust}"
        ttl = CACHE_TTL.get(interval, 3600) if end is None else 30 * 86400
        df = self._load_cache(key, ttl)
        if df is None:
            raw = yf.Ticker(ticker).history(
                period=period if start is None else None, start=start, end=end,
                interval=src_interval, auto_adjust=self.auto_adjust,
            )
            df = _clean(raw, src_interval)
            self._save_cache(key, df)
        if interval == "4h" and not df.empty:
            df = resample(df, "4h")
        return df

    def history_many(self, tickers: list[str], interval: str = "1d", period: str | None = None,
                     start: str | None = None, end: str | None = None) -> dict[str, pd.DataFrame]:
        """複数銘柄の一括取得（スクリーニング・バックテスト用）。"""
        import yfinance as yf

        if start is None and period is None:
            period = INTERVAL_PERIOD.get(interval, "2y")
        result: dict[str, pd.DataFrame] = {}
        missing = []
        for t in tickers:
            key = f"{t}|{interval}|{period}|{start}|{end}|{self.auto_adjust}"
            ttl = CACHE_TTL.get(interval, 3600) if end is None else 30 * 86400
            cached = self._load_cache(key, ttl)
            if cached is not None:
                result[t] = cached
            else:
                missing.append(t)
        for i in range(0, len(missing), 50):
            chunk = missing[i:i + 50]
            raw = yf.download(
                chunk, period=period if start is None else None, start=start, end=end,
                interval=interval, auto_adjust=self.auto_adjust, group_by="ticker",
                threads=True, progress=False,
            )
            for t in chunk:
                try:
                    sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                except KeyError:
                    continue
                df = _clean(sub, interval)
                if not df.empty:
                    key = f"{t}|{interval}|{period}|{start}|{end}|{self.auto_adjust}"
                    self._save_cache(key, df)
                    result[t] = df
        return result


class SyntheticProvider:
    """オフライン検証・デモ用の合成データ（レジームが切り替わる幾何ブラウン運動）。
    実売買の判断には使わないこと。"""

    def __init__(self, seed: int = 0):
        self.seed = seed

    def _gen(self, ticker: str, n: int, freq: str, start: str = "2015-01-01") -> pd.DataFrame:
        h = int(hashlib.md5(f"{ticker}{freq}{self.seed}".encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(h)
        scale = {"1d": 1.0, "1wk": np.sqrt(5), "1h": 1 / np.sqrt(6.5), "4h": 1 / np.sqrt(1.6),
                 "5m": 1 / np.sqrt(78), "15m": 1 / np.sqrt(26), "30m": 1 / np.sqrt(13)}.get(freq, 1.0)
        regimes = rng.choice([-0.0008, 0.0002, 0.0012], size=n // 60 + 1, p=[0.3, 0.3, 0.4])
        mu = np.repeat(regimes, 60)[:n] * scale**2
        vol = 0.018 * scale * (1 + 0.5 * np.abs(np.sin(np.arange(n) / 90)))
        ret = mu + vol * rng.standard_normal(n)
        close = 1000 * np.exp(np.cumsum(ret))
        open_ = close * np.exp(rng.normal(0, vol / 3))
        open_[1:] = close[:-1] * np.exp(rng.normal(0, vol[1:] / 3))
        high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0, vol / 2)))
        low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0, vol / 2)))
        volume = rng.lognormal(13, 0.4, n) * (1 + 5 * np.abs(ret))
        pfreq = {"1d": "B", "1wk": "W-FRI", "1h": "h", "4h": "4h", "5m": "5min", "15m": "15min",
                 "30m": "30min"}.get(freq, "B")
        idx = pd.date_range(start, periods=n, freq=pfreq)
        return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                             "Volume": volume.round()}, index=idx)

    def history(self, ticker: str, interval: str = "1d", period: str | None = None,
                start: str | None = None, end: str | None = None) -> pd.DataFrame:
        n = {"1d": 2500, "1wk": 520, "1h": 3000, "4h": 1500, "5m": 3000, "15m": 2000, "30m": 1500}.get(interval, 2500)
        df = self._gen(ticker, n, interval)
        if start:
            df = df[df.index >= pd.Timestamp(start)]
        if end:
            df = df[df.index < pd.Timestamp(end)]
        return df

    def history_many(self, tickers, interval="1d", period=None, start=None, end=None):
        return {t: self.history(t, interval, period, start, end) for t in tickers}


def get_provider(offline: bool = False):
    return SyntheticProvider() if offline else YFinanceProvider()
