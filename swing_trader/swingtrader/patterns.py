"""ローソク足パターン・ダイバージェンス・サポレジ・フィボナッチ。"""
from __future__ import annotations

import numpy as np
import pandas as pd


def candle_patterns(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = df["Open"], df["High"], df["Low"], df["Close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    upper = h - pd.concat([o, c], axis=1).max(axis=1)
    lower = pd.concat([o, c], axis=1).min(axis=1) - l
    po, pc = o.shift(1), c.shift(1)
    trend_dn = c.shift(1) < c.shift(6)  # 直前が下落基調
    trend_up = c.shift(1) > c.shift(6)

    out = pd.DataFrame(index=df.index)
    out["doji"] = body <= 0.1 * rng
    out["hammer"] = trend_dn & (lower >= 2 * body) & (upper <= 0.3 * body + 0.1 * rng)
    out["shooting_star"] = trend_up & (upper >= 2 * body) & (lower <= 0.3 * body + 0.1 * rng)
    out["bull_engulf"] = (pc < po) & (c > o) & (c >= po) & (o <= pc)
    out["bear_engulf"] = (pc > po) & (c < o) & (c <= po) & (o >= pc)
    out["piercing"] = (pc < po) & (c > o) & (o < pc) & (c > (po + pc) / 2) & (c < po)
    out["dark_cloud"] = (pc > po) & (c < o) & (o > pc) & (c < (po + pc) / 2) & (c > po)
    # 明けの明星 / 宵の明星（3本）
    o2, c2 = o.shift(2), c.shift(2)
    small1 = (c.shift(1) - o.shift(1)).abs() < 0.3 * (c2 - o2).abs()
    out["morning_star"] = (c2 < o2) & small1 & (c > o) & (c > (o2 + c2) / 2)
    out["evening_star"] = (c2 > o2) & small1 & (c < o) & (c < (o2 + c2) / 2)
    out["three_white"] = (c > o) & (c.shift(1) > o.shift(1)) & (c2 > o2) & (c > c.shift(1)) & (c.shift(1) > c2)
    out["three_black"] = (c < o) & (c.shift(1) < o.shift(1)) & (c2 < o2) & (c < c.shift(1)) & (c.shift(1) < c2)
    out["inside_bar"] = (h < h.shift(1)) & (l > l.shift(1))
    out["gap_up"] = l > h.shift(1)
    out["gap_down"] = h < l.shift(1)
    return out.fillna(False).astype(bool)


BULLISH = ["hammer", "bull_engulf", "piercing", "morning_star", "three_white"]
BEARISH = ["shooting_star", "bear_engulf", "dark_cloud", "evening_star", "three_black"]
JP_NAMES = {
    "doji": "十字線", "hammer": "ハンマー（下ヒゲ陽線）", "shooting_star": "流れ星（上ヒゲ）",
    "bull_engulf": "強気の包み足", "bear_engulf": "弱気の包み足", "piercing": "切り込み線",
    "dark_cloud": "かぶせ線", "morning_star": "明けの明星", "evening_star": "宵の明星",
    "three_white": "赤三兵", "three_black": "黒三兵", "inside_bar": "はらみ足",
    "gap_up": "窓開け上昇", "gap_down": "窓開け下落",
}


def swing_points(s_high: pd.Series, s_low: pd.Series, k: int = 5) -> tuple[pd.Series, pd.Series]:
    """左右 k 本で最高/最安のスイング高値・安値。確定は k 本後なので、
    戻り値は「確定した時点」の位置にずらしてある（先読みなし）。"""
    w = 2 * k + 1
    is_hi = s_high == s_high.rolling(w, center=True).max()
    is_lo = s_low == s_low.rolling(w, center=True).min()
    hi = s_high.where(is_hi).shift(k)
    lo = s_low.where(is_lo).shift(k)
    return hi, lo


def support_resistance(df: pd.DataFrame, k: int = 5, lookback: int = 120, tol: float = 0.015,
                       max_levels: int = 4) -> dict:
    """直近 lookback 本のスイング点をクラスタリングして支持線・抵抗線を返す。"""
    d = df.tail(lookback + k)
    hi, lo = swing_points(d["High"], d["Low"], k)
    pts = pd.concat([hi.dropna(), lo.dropna()]).sort_values().to_numpy()
    price = float(df["Close"].iloc[-1])
    clusters: list[list[float]] = []
    for p in pts:
        if clusters and abs(p - np.mean(clusters[-1])) / p <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    levels = [(float(np.mean(cl)), len(cl)) for cl in clusters]
    sup = sorted([lv for lv in levels if lv[0] < price], key=lambda x: -x[0])[:max_levels]
    res = sorted([lv for lv in levels if lv[0] > price], key=lambda x: x[0])[:max_levels]
    return {"support": sup, "resistance": res}


def fibonacci(df: pd.DataFrame, lookback: int = 120) -> dict:
    d = df.tail(lookback)
    hi, lo = float(d["High"].max()), float(d["Low"].min())
    up = d["High"].idxmax() > d["Low"].idxmin()  # 安値→高値の上昇波
    span = hi - lo
    ratios = [0.236, 0.382, 0.5, 0.618, 0.786]
    if up:
        levels = {f"{r:.3f}": hi - span * r for r in ratios}
    else:
        levels = {f"{r:.3f}": lo + span * r for r in ratios}
    return {"direction": "上昇波の押し目" if up else "下落波の戻り", "high": hi, "low": lo, "levels": levels}


def divergence(price: pd.Series, osc: pd.Series, k: int = 5, lookback: int = 60) -> pd.DataFrame:
    """価格とオシレーターのダイバージェンス（確定したスイング点同士で比較）。
    bull: 価格は安値切り下げ・オシレーターは安値切り上げ。bear はその逆。"""
    hi_p, lo_p = swing_points(price, price, k)
    bull = pd.Series(False, index=price.index)
    bear = pd.Series(False, index=price.index)
    last_lo = last_hi = None  # (位置, 価格, osc)
    p_arr = price.to_numpy()
    o_arr = osc.to_numpy()
    idx_lo = np.flatnonzero(~np.isnan(lo_p.to_numpy()))
    idx_hi = np.flatnonzero(~np.isnan(hi_p.to_numpy()))
    for i in idx_lo:
        piv = i - k
        cur = (i, p_arr[piv], o_arr[piv])
        if last_lo and i - last_lo[0] <= lookback and cur[1] < last_lo[1] and cur[2] > last_lo[2]:
            bull.iloc[i] = True
        last_lo = cur
    for i in idx_hi:
        piv = i - k
        cur = (i, p_arr[piv], o_arr[piv])
        if last_hi and i - last_hi[0] <= lookback and cur[1] > last_hi[1] and cur[2] < last_hi[2]:
            bear.iloc[i] = True
        last_hi = cur
    return pd.DataFrame({"bull_div": bull, "bear_div": bear})


def distribution_days(df: pd.DataFrame, n: int = 25, thresh: float = -1.0) -> pd.Series:
    """売り抜け日の数（前日比 thresh%（個別株は既定 -1%）以下の下落かつ出来高増加）を直近 n 本でカウント。"""
    chg = df["Close"].pct_change() * 100
    dd = (chg <= thresh) & (df["Volume"] > df["Volume"].shift(1))
    return dd.rolling(n).sum()
