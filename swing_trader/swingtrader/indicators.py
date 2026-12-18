"""テクニカル指標ライブラリ（pandas / numpy のみで実装、TA-Lib 不要）。

すべての関数は OHLCV の DataFrame（列: Open, High, Low, Close, Volume）または
Series を受け取り、Series / DataFrame を返す。未来の値を参照しない（先読みなし）。
`add_all()` で分析に使う全指標を一括付与する。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- 移動平均系


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def rma(s: pd.Series, n: int) -> pd.Series:
    """Wilder の平滑化（RSI / ATR / ADX で使用）。"""
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def wma(s: pd.Series, n: int) -> pd.Series:
    w = np.arange(1, n + 1, dtype=float)
    return s.rolling(n, min_periods=n).apply(lambda x: np.dot(x, w) / w.sum(), raw=True)


def hma(s: pd.Series, n: int) -> pd.Series:
    """Hull 移動平均。"""
    return wma(2 * wma(s, n // 2) - wma(s, n), int(np.sqrt(n)))


def dema(s: pd.Series, n: int) -> pd.Series:
    e = ema(s, n)
    return 2 * e - ema(e, n)


def tema(s: pd.Series, n: int) -> pd.Series:
    e1 = ema(s, n)
    e2 = ema(e1, n)
    return 3 * e1 - 3 * e2 + ema(e2, n)


def vwma(df: pd.DataFrame, n: int) -> pd.Series:
    pv = (df["Close"] * df["Volume"]).rolling(n).sum()
    return pv / df["Volume"].rolling(n).sum().replace(0, np.nan)


# ---------------------------------------------------------------- ボラティリティ


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["Close"].shift(1)
    return pd.concat(
        [df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1
    ).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return rma(true_range(df), n)


def natr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return atr(df, n) / df["Close"] * 100


def bollinger(s: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    return pd.DataFrame(
        {
            "bb_mid": mid,
            "bb_up": up,
            "bb_lo": lo,
            "bb_pctb": (s - lo) / (up - lo),
            "bb_width": (up - lo) / mid,
        }
    )


def keltner(df: pd.DataFrame, n: int = 20, k: float = 1.5) -> pd.DataFrame:
    mid = ema(df["Close"], n)
    a = atr(df, n)
    return pd.DataFrame({"kc_mid": mid, "kc_up": mid + k * a, "kc_lo": mid - k * a})


def donchian(df: pd.DataFrame, n: int = 20) -> pd.DataFrame:
    """当日を含まない過去 n 本の高値・安値（ブレイク判定用に 1 本ずらす）。"""
    return pd.DataFrame(
        {
            f"dc_hi{n}": df["High"].rolling(n).max().shift(1),
            f"dc_lo{n}": df["Low"].rolling(n).min().shift(1),
        }
    )


def hist_vol(s: pd.Series, n: int = 20, periods_per_year: int = 252) -> pd.Series:
    return np.log(s / s.shift(1)).rolling(n).std() * np.sqrt(periods_per_year) * 100


def squeeze(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """TTM スクイーズ: ボリンジャーバンドがケルトナーチャネル内に収まっている状態。"""
    bb = bollinger(df["Close"], n, 2.0)
    kc = keltner(df, n, 1.5)
    return (bb["bb_up"] < kc["kc_up"]) & (bb["bb_lo"] > kc["kc_lo"])


def chandelier_long(df: pd.DataFrame, n: int = 22, k: float = 3.0) -> pd.Series:
    return df["High"].rolling(n).max() - k * atr(df, n)


# ---------------------------------------------------------------- トレンド系


def macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    m = ema(s, fast) - ema(s, slow)
    sig = ema(m, signal)
    return pd.DataFrame({"macd": m, "macd_sig": sig, "macd_hist": m - sig})


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["High"].diff()
    dn = -df["Low"].diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = rma(true_range(df), n)
    pdi = 100 * rma(plus_dm, n) / tr
    mdi = 100 * rma(minus_dm, n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"adx": rma(dx, n), "pdi": pdi, "mdi": mdi})


def aroon(df: pd.DataFrame, n: int = 25) -> pd.DataFrame:
    up = df["High"].rolling(n + 1).apply(lambda x: x.argmax() / n * 100, raw=True)
    dn = df["Low"].rolling(n + 1).apply(lambda x: x.argmin() / n * 100, raw=True)
    return pd.DataFrame({"aroon_up": up, "aroon_dn": dn, "aroon_osc": up - dn})


def ichimoku(df: pd.DataFrame, t: int = 9, k: int = 26, s: int = 52) -> pd.DataFrame:
    """一目均衡表。先行スパンは k 本先にずらした値を「現在の足に対応する雲」として返す
    （＝ k 本前に計算された値。先読みなし）。遅行スパンは比較用に k 本前の終値との差を返す。"""
    hi, lo = df["High"], df["Low"]
    tenkan = (hi.rolling(t).max() + lo.rolling(t).min()) / 2
    kijun = (hi.rolling(k).max() + lo.rolling(k).min()) / 2
    span_a = ((tenkan + kijun) / 2).shift(k)
    span_b = ((hi.rolling(s).max() + lo.rolling(s).min()) / 2).shift(k)
    return pd.DataFrame(
        {
            "ichi_tenkan": tenkan,
            "ichi_kijun": kijun,
            "ichi_span_a": span_a,
            "ichi_span_b": span_b,
            # 遅行スパンが k 本前の価格より上か（>0 で好転）
            "ichi_chikou_diff": df["Close"] - df["Close"].shift(k),
        }
    )


def psar(df: pd.DataFrame, step: float = 0.02, max_step: float = 0.2) -> pd.DataFrame:
    hi, lo = df["High"].to_numpy(), df["Low"].to_numpy()
    n = len(df)
    sar = np.full(n, np.nan)
    trend = np.zeros(n)
    if n < 3:
        return pd.DataFrame({"psar": sar, "psar_up": trend}, index=df.index)
    up = True
    af = step
    ep = hi[0]
    sar[0] = lo[0]
    trend[0] = 1
    for i in range(1, n):
        prev = sar[i - 1]
        cur = prev + af * (ep - prev)
        if up:
            cur = min(cur, lo[i - 1], lo[i - 2] if i >= 2 else lo[i - 1])
            if lo[i] < cur:
                up, cur, ep, af = False, ep, lo[i], step
            elif hi[i] > ep:
                ep, af = hi[i], min(af + step, max_step)
        else:
            cur = max(cur, hi[i - 1], hi[i - 2] if i >= 2 else hi[i - 1])
            if hi[i] > cur:
                up, cur, ep, af = True, ep, hi[i], step
            elif lo[i] < ep:
                ep, af = lo[i], min(af + step, max_step)
        sar[i] = cur
        trend[i] = 1 if up else -1
    return pd.DataFrame({"psar": sar, "psar_up": trend}, index=df.index)


def supertrend(df: pd.DataFrame, n: int = 10, k: float = 3.0) -> pd.DataFrame:
    a = atr(df, n).to_numpy()
    mid = ((df["High"] + df["Low"]) / 2).to_numpy()
    close = df["Close"].to_numpy()
    upper = mid + k * a
    lower = mid - k * a
    m = len(df)
    st = np.full(m, np.nan)
    direction = np.zeros(m)
    fu, fl = upper.copy(), lower.copy()
    for i in range(1, m):
        if np.isnan(a[i]):
            continue
        if np.isnan(fu[i - 1]):
            fu[i], fl[i] = upper[i], lower[i]
            direction[i] = 1
            st[i] = fl[i]
            continue
        fu[i] = upper[i] if (upper[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lower[i] if (lower[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
        prev_dir = direction[i - 1] if direction[i - 1] != 0 else 1
        if prev_dir == 1 and close[i] < fl[i]:
            direction[i] = -1
        elif prev_dir == -1 and close[i] > fu[i]:
            direction[i] = 1
        else:
            direction[i] = prev_dir
        st[i] = fl[i] if direction[i] == 1 else fu[i]
    return pd.DataFrame({"supertrend": st, "st_dir": direction}, index=df.index)


def linreg_slope(s: pd.Series, n: int = 20) -> pd.Series:
    """回帰直線の傾き（終値に対する % / 本）。"""
    x = np.arange(n, dtype=float)
    x -= x.mean()
    denom = (x**2).sum()
    slope = s.rolling(n).apply(lambda y: np.dot(x, y - y.mean()) / denom, raw=True)
    return slope / s * 100


# ---------------------------------------------------------------- オシレーター


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    gain = rma(d.clip(lower=0), n)
    loss = rma(-d.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0).where(gain.notna())


def stochastic(df: pd.DataFrame, k: int = 14, d: int = 3, smooth: int = 3) -> pd.DataFrame:
    ll = df["Low"].rolling(k).min()
    hh = df["High"].rolling(k).max()
    raw = 100 * (df["Close"] - ll) / (hh - ll).replace(0, np.nan)
    kk = raw.rolling(smooth).mean()
    return pd.DataFrame({"stoch_k": kk, "stoch_d": kk.rolling(d).mean()})


def stoch_rsi(s: pd.Series, n: int = 14, k: int = 3, d: int = 3) -> pd.DataFrame:
    r = rsi(s, n)
    lo, hi = r.rolling(n).min(), r.rolling(n).max()
    raw = 100 * (r - lo) / (hi - lo).replace(0, np.nan)
    kk = raw.rolling(k).mean()
    return pd.DataFrame({"srsi_k": kk, "srsi_d": kk.rolling(d).mean()})


def williams_r(df: pd.DataFrame, n: int = 14) -> pd.Series:
    hh, ll = df["High"].rolling(n).max(), df["Low"].rolling(n).min()
    return -100 * (hh - df["Close"]) / (hh - ll).replace(0, np.nan)


def cci(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    ma = tp.rolling(n).mean()
    md = tp.rolling(n).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - ma) / (0.015 * md.replace(0, np.nan))


def roc(s: pd.Series, n: int = 12) -> pd.Series:
    return (s / s.shift(n) - 1) * 100


def momentum(s: pd.Series, n: int = 10) -> pd.Series:
    return s - s.shift(n)


def trix(s: pd.Series, n: int = 15) -> pd.Series:
    e = ema(ema(ema(s, n), n), n)
    return e.pct_change() * 100


def ultimate_osc(df: pd.DataFrame, a: int = 7, b: int = 14, c: int = 28) -> pd.Series:
    pc = df["Close"].shift(1)
    bp = df["Close"] - pd.concat([df["Low"], pc], axis=1).min(axis=1)
    tr = true_range(df)
    avg = lambda n: bp.rolling(n).sum() / tr.rolling(n).sum()  # noqa: E731
    return 100 * (4 * avg(a) + 2 * avg(b) + avg(c)) / 7


def awesome_osc(df: pd.DataFrame) -> pd.Series:
    mid = (df["High"] + df["Low"]) / 2
    return sma(mid, 5) - sma(mid, 34)


def tsi(s: pd.Series, long: int = 25, short: int = 13) -> pd.Series:
    d = s.diff()
    num = ema(ema(d, long), short)
    den = ema(ema(d.abs(), long), short)
    return 100 * num / den.replace(0, np.nan)


# ---------------------------------------------------------------- 出来高系


def obv(df: pd.DataFrame) -> pd.Series:
    sign = np.sign(df["Close"].diff()).fillna(0)
    return (sign * df["Volume"]).cumsum()


def ad_line(df: pd.DataFrame) -> pd.Series:
    rng = (df["High"] - df["Low"]).replace(0, np.nan)
    mfm = ((df["Close"] - df["Low"]) - (df["High"] - df["Close"])) / rng
    return (mfm.fillna(0) * df["Volume"]).cumsum()


def cmf(df: pd.DataFrame, n: int = 20) -> pd.Series:
    rng = (df["High"] - df["Low"]).replace(0, np.nan)
    mfm = ((df["Close"] - df["Low"]) - (df["High"] - df["Close"])) / rng
    mfv = mfm.fillna(0) * df["Volume"]
    return mfv.rolling(n).sum() / df["Volume"].rolling(n).sum().replace(0, np.nan)


def mfi(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    rmf = tp * df["Volume"]
    pos = rmf.where(tp > tp.shift(1), 0.0).rolling(n).sum()
    neg = rmf.where(tp < tp.shift(1), 0.0).rolling(n).sum()
    return 100 - 100 / (1 + pos / neg.replace(0, np.nan))


def force_index(df: pd.DataFrame, n: int = 13) -> pd.Series:
    return ema(df["Close"].diff() * df["Volume"], n)


def vwap_session(df: pd.DataFrame) -> pd.Series:
    """日中足用: 日ごとにリセットされる VWAP。"""
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    day = pd.Index(df.index.date)
    pv = (tp * df["Volume"]).groupby(day).cumsum()
    vv = df["Volume"].groupby(day).cumsum().replace(0, np.nan)
    return pd.Series(pv.to_numpy() / vv.to_numpy(), index=df.index)


def anchored_vwap(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """日足以上用: 直近 n 本のローリング VWAP。"""
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    return (tp * df["Volume"]).rolling(n).sum() / df["Volume"].rolling(n).sum().replace(0, np.nan)


def volume_ratio(df: pd.DataFrame, n: int = 20) -> pd.Series:
    return df["Volume"] / df["Volume"].rolling(n).mean().shift(1).replace(0, np.nan)


def elder_ray(df: pd.DataFrame, n: int = 13) -> pd.DataFrame:
    e = ema(df["Close"], n)
    return pd.DataFrame({"bull_power": df["High"] - e, "bear_power": df["Low"] - e})


def heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    ha_close = (df["Open"] + df["High"] + df["Low"] + df["Close"]) / 4
    ha_open = np.empty(len(df))
    ha_open[0] = (df["Open"].iloc[0] + df["Close"].iloc[0]) / 2
    hc = ha_close.to_numpy()
    for i in range(1, len(df)):
        ha_open[i] = (ha_open[i - 1] + hc[i - 1]) / 2
    ha_open = pd.Series(ha_open, index=df.index)
    return pd.DataFrame(
        {
            "ha_open": ha_open,
            "ha_close": ha_close,
            "ha_bull": ha_close > ha_open,
        }
    )


# ---------------------------------------------------------------- 価格水準


def pivot_points(df: pd.DataFrame) -> pd.DataFrame:
    """前の足の HLC から算出するクラシック・ピボット（現在の足で使う水準）。"""
    h, l, c = df["High"].shift(1), df["Low"].shift(1), df["Close"].shift(1)
    p = (h + l + c) / 3
    return pd.DataFrame(
        {
            "pivot": p,
            "pivot_r1": 2 * p - l,
            "pivot_s1": 2 * p - h,
            "pivot_r2": p + (h - l),
            "pivot_s2": p - (h - l),
        }
    )


def relative_strength(close: pd.Series, bench: pd.Series | None, n: int = 63) -> pd.Series:
    """ベンチマーク比の相対力（n 本リターン差、%）。bench がなければ NaN。"""
    if bench is None or bench.empty:
        return pd.Series(np.nan, index=close.index)
    b = bench.reindex(close.index).ffill()
    return (roc(close, n) - roc(b, n))


# ---------------------------------------------------------------- 一括付与


def add_all(df: pd.DataFrame, intraday: bool = False, bench: pd.Series | None = None,
            periods_per_year: int = 252) -> pd.DataFrame:
    """分析で使う全指標を付与した DataFrame を返す（元の df は変更しない）。"""
    out = df.copy()
    c = out["Close"]
    for n in (5, 10, 20, 25, 50, 75, 100, 150, 200):
        out[f"sma{n}"] = sma(c, n)
    for n in (8, 13, 20, 21, 50, 200):
        out[f"ema{n}"] = ema(c, n)
    out["hma21"] = hma(c, 21)
    out["vwma20"] = vwma(out, 20)
    out["atr"] = atr(out, 14)
    out["natr"] = out["atr"] / c * 100
    out = out.join(bollinger(c, 20, 2.0))
    out = out.join(keltner(out, 20, 1.5))
    out = out.join(donchian(out, 20))
    out = out.join(donchian(out, 55))
    out["hv20"] = hist_vol(c, 20, periods_per_year)
    out["squeeze"] = squeeze(out, 20)
    out["chandelier"] = chandelier_long(out, 22, 3.0)
    out = out.join(macd(c))
    out = out.join(adx(out, 14))
    out = out.join(aroon(out, 25))
    out = out.join(ichimoku(out))
    out = out.join(psar(out))
    out = out.join(supertrend(out, 10, 3.0))
    out["lr_slope20"] = linreg_slope(c, 20)
    out["rsi"] = rsi(c, 14)
    out["rsi2"] = rsi(c, 2)
    out = out.join(stochastic(out))
    out = out.join(stoch_rsi(c))
    out["willr"] = williams_r(out)
    out["cci"] = cci(out)
    out["roc12"] = roc(c, 12)
    out["roc63"] = roc(c, 63)
    out["roc126"] = roc(c, 126)
    out["roc252"] = roc(c, 252)
    # 複合モメンタム（直近1ヶ月の短期反転を除く 3/6/12ヶ月）
    out["mom"] = (roc(c.shift(21), 42) + roc(c.shift(21), 105) + roc(c.shift(21), 231)) / 3
    out["mom10"] = momentum(c, 10)
    out["trix"] = trix(c)
    out["uo"] = ultimate_osc(out)
    out["ao"] = awesome_osc(out)
    out["tsi"] = tsi(c)
    out["obv"] = obv(out)
    out["obv_ema20"] = ema(out["obv"], 20)
    out["ad"] = ad_line(out)
    out["cmf"] = cmf(out)
    out["mfi"] = mfi(out)
    out["force"] = force_index(out)
    out["vol_ratio"] = volume_ratio(out)
    out = out.join(elder_ray(out))
    out = out.join(heikin_ashi(out))
    out = out.join(pivot_points(out))
    out["vwap"] = vwap_session(out) if intraday else anchored_vwap(out, 20)
    lookback = min(252, len(out))
    out["hi52"] = out["High"].rolling(lookback, min_periods=20).max()
    out["lo52"] = out["Low"].rolling(lookback, min_periods=20).min()
    out["rs63"] = relative_strength(c, bench, 63)
    return out
