"""保有期間別のスイング戦略。

すべての戦略は日足（＋確定済み週足フィルター）で判定し、シグナルは当日終値で確定、
売買は翌営業日の始値で行う前提（バックテストも同じ前提で先読みを排除）。

- short_swing  : 数日〜2週間。上昇トレンド中の短期押し目からの反発を買う
- medium_swing : 2週間〜2ヶ月。中期上昇トレンドの押し目終了（MACD/EMA20 回復）を買う
- position     : 1〜6ヶ月。トレンドテンプレート合格銘柄の高値ブレイクを買い、トレンドに乗り続ける
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import indicators as ind
from .signals import prepare


def weekly_features(daily: pd.DataFrame) -> pd.DataFrame:
    """日足から週足を作り、確定済みの週足指標だけを日足に割り当てる。"""
    w = daily.resample("W-FRI").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    ).dropna(subset=["Close"])
    f = pd.DataFrame(index=w.index)
    f["w_close"] = w["Close"]
    f["w_ema10"] = ind.ema(w["Close"], 10)
    f["w_ema30"] = ind.ema(w["Close"], 30)
    f["w_sma40"] = ind.sma(w["Close"], 40)
    f["w_rsi"] = ind.rsi(w["Close"], 14)
    f["w_macd_hist"] = ind.macd(w["Close"])["macd_hist"]
    f["w_trend_up"] = (f["w_close"] > f["w_ema10"]) & (f["w_ema10"] > f["w_ema30"])
    f["w_trend_dn"] = (f["w_close"] < f["w_ema10"]) & (f["w_ema10"] < f["w_ema30"])
    # 週足ラベル（金曜）以降の日付にのみ反映される＝確定後に利用（先読みなし）
    out = f.reindex(daily.index.union(f.index)).ffill().reindex(daily.index)
    return out


def build_frame(daily: pd.DataFrame, bench: pd.Series | None = None) -> pd.DataFrame:
    d = prepare(daily, intraday=False, bench=bench)
    return d.join(weekly_features(daily))


@dataclass
class Strategy:
    name: str = "base"
    label: str = ""
    horizon: str = ""
    params: dict = field(default_factory=dict)
    trail_atr: float | None = None      # シャンデリア型トレーリング（最高値 - k*ATR）
    max_hold: int | None = None         # 最大保有日数（時間切れ決済）
    breakeven_r: float | None = None    # 含み益が何 R に達したら建値にストップを移すか
    target_r: float | None = None       # 利確目標（R 倍数）。None ならトレーリングのみ

    def signals(self, d: pd.DataFrame) -> pd.DataFrame:  # pragma: no cover - 抽象
        raise NotImplementedError

    def p(self, key, default):
        return self.params.get(key, default)

    def _finish(self, d, entry, setup, exit_, stop) -> pd.DataFrame:
        c = d["Close"]
        stop = stop.where(stop < c)
        risk = c - stop
        target = c + self.target_r * risk if self.target_r else pd.Series(np.nan, index=d.index)
        rank = d["roc63"].fillna(0) + d.get("rs63", pd.Series(0, index=d.index)).fillna(0)
        return pd.DataFrame({
            "entry": (entry & stop.notna()).fillna(False).astype(bool),
            "setup": setup.fillna(False).astype(bool),
            "exit": exit_.fillna(False).astype(bool),
            "stop": stop,
            "target": target,
            "risk_pct": risk / c * 100,
            "rank": rank,
        }, index=d.index)


class ShortSwing(Strategy):
    def __init__(self, **params):
        super().__init__("short_swing", "短期スイング（押し目反発）", "数日〜2週間", params,
                         trail_atr=None, max_hold=params.get("max_hold", 10), breakeven_r=1.0,
                         target_r=params.get("target_r", 2.0))

    def signals(self, d):
        c, a = d["Close"], d["atr"]
        regime = (c > d["sma200"]) & (d["sma50"] > d["sma200"]) & ~d["w_trend_dn"].fillna(False).astype(bool)
        dipped = (d["rsi2"].rolling(3).min() < self.p("rsi2_th", 10)) | \
                 (d["Low"].rolling(3).min() <= d["ema20"]) | (d["Low"].rolling(3).min() <= d["bb_lo"])
        reversal = (c > d["High"].shift(1)) & (c > d["Open"])
        entry = regime & dipped & reversal & (c > d["sma50"]) & (d["rsi"] < 65)
        near_ema = (c - d["ema20"]).abs() <= 1.0 * a
        setup = regime & ~entry & ((d["rsi2"] < 25) | near_ema) & d["rsi"].between(35, 58)
        exit_ = (d["rsi"] > self.p("exit_rsi", 72)) | (c < d["sma50"])
        swing_lo = d["Low"].rolling(5).min() - 0.25 * a
        stop = pd.concat([swing_lo, c - 2.5 * a], axis=1).max(axis=1)
        stop = stop.where(c - stop >= 0.8 * a, c - 0.8 * a)
        return self._finish(d, entry, setup, exit_, stop)


class MediumSwing(Strategy):
    def __init__(self, **params):
        super().__init__("medium_swing", "中期スイング（トレンド押し目）", "2週間〜2ヶ月", params,
                         trail_atr=params.get("trail_atr", 3.0), max_hold=params.get("max_hold", 60),
                         breakeven_r=1.5, target_r=None)

    def signals(self, d):
        c, a = d["Close"], d["atr"]
        regime = (d["ema20"] > d["ema50"]) & (d["ema50"] > d["sma200"]) & \
                 (d["adx"] > self.p("adx_th", 18)) & d["w_trend_up"].fillna(False).astype(bool)
        macd_up = (d["macd_hist"] > 0) & (d["macd_hist"].shift(1) <= 0)
        reclaim = (c > d["ema20"]) & ((c.shift(1) < d["ema20"].shift(1)).rolling(5).max() > 0)
        entry = regime & (macd_up | reclaim) & (c > d["ema50"]) & d["rsi"].between(45, 70)
        pullback = (c < d["ema20"]) & (c > d["ema50"])
        setup = regime & ~entry & pullback & (d["macd_hist"] > d["macd_hist"].shift(1))
        exit_ = ((c < d["ema50"]) & (c.shift(1) < d["ema50"].shift(1))) | (c < d["w_ema30"])
        swing_lo = d["Low"].rolling(10).min() - 0.25 * a
        stop = pd.concat([swing_lo, c - 3.0 * a], axis=1).max(axis=1)
        stop = stop.where(c - stop >= 1.0 * a, c - 1.0 * a)
        return self._finish(d, entry, setup, exit_, stop)


class PositionTrend(Strategy):
    def __init__(self, **params):
        super().__init__("position", "ポジション（ブレイクアウト・トレンド追随）", "1〜6ヶ月", params,
                         trail_atr=params.get("trail_atr", 5.0), max_hold=params.get("max_hold", 180),
                         breakeven_r=2.0, target_r=None)

    def template(self, d):
        c = d["Close"]
        t = (c > d["sma50"]) & (d["sma50"] > d["sma150"]) & (d["sma150"] > d["sma200"]) & \
            (d["sma200"] > d["sma200"].shift(20)) & (c >= 0.75 * d["hi52"]) & (c >= 1.25 * d["lo52"])
        if d["rs63"].notna().any():
            t &= d["rs63"] > 0
        return t & ~d["w_trend_dn"].fillna(False).astype(bool)

    def signals(self, d):
        c, a = d["Close"], d["atr"]
        tmpl = self.template(d)
        breakout = (c > d["dc_hi55"]) & (d["vol_ratio"] >= self.p("vol_th", 1.3))
        sq_release = (d["squeeze"].shift(1).rolling(10).max() > 0) & ~d["squeeze"] & (c > d["dc_hi20"])
        entry = tmpl & (breakout | sq_release)
        contracting = (a / a.shift(50) < 0.85) | (d["squeeze"])
        setup = tmpl & ~entry & (c >= 0.95 * d["dc_hi55"]) & contracting
        exit_ = (c < d["sma50"]) & (c.shift(1) < d["sma50"].shift(1))
        stop = pd.concat([c * (1 - self.p("stop_pct", 0.08)), c - 3.0 * a], axis=1).max(axis=1)
        return self._finish(d, entry, setup, exit_, stop)


class Momentum(Strategy):
    """銘柄間のモメンタム上位を保有し、順位が落ちたら入れ替える（ローテーション）。
    監視リスト全体の順位（mom_pct）を使う。単独銘柄の分析では指数比の相対力で代用。"""

    def __init__(self, **params):
        super().__init__("momentum", "モメンタム・ローテーション（強い銘柄に乗り換え）", "1〜6ヶ月", params,
                         trail_atr=params.get("trail_atr", 5.0), max_hold=None, breakeven_r=None, target_r=None)

    def _pct(self, d):
        if "mom_pct" in d and d["mom_pct"].notna().any():
            return d["mom_pct"]
        # 単独分析のフォールバック: 指数より強く、絶対モメンタムもプラスなら上位扱い
        strong = (d["rs63"] > 0) & (d["mom"] > 0)
        return strong.astype(float).where(d["mom"].notna())

    def signals(self, d):
        c, a = d["Close"], d["atr"]
        pct = self._pct(d)
        trend = (c > d["sma100"]) & (d["mom"] > 0) & ~d["w_trend_dn"].fillna(False).astype(bool)
        entry = trend & (pct >= self.p("entry_pct", 0.8))
        setup = trend & ~entry & (pct >= self.p("entry_pct", 0.8) - 0.15) & (pct > pct.shift(5))
        exit_ = (pct < self.p("exit_pct", 0.5)) | (c < d["sma100"])
        stop = pd.concat([c - self.p("stop_atr", 4.0) * a, c * 0.85], axis=1).max(axis=1)
        out = self._finish(d, entry, setup, exit_, stop)
        out["rank"] = pct.fillna(0) * 100 + d["mom"].fillna(0) / 1000
        return out


STRATEGIES = {"short_swing": ShortSwing, "medium_swing": MediumSwing, "position": PositionTrend,
              "momentum": Momentum}


def get_strategy(name: str, **params) -> Strategy:
    if name not in STRATEGIES:
        raise ValueError(f"不明な戦略: {name}（{', '.join(STRATEGIES)}）")
    return STRATEGIES[name](**params)


# ------------------------------------------------------------ 下落兆候・リスク判定


def risk_flags(d: pd.DataFrame) -> list[tuple[int, str]]:
    """最新足のリスク（下落兆候）を (重要度 1-3, 説明) で返す。"""
    if len(d) < 60:
        return []
    r, p = d.iloc[-1], d.iloc[-2]
    c = r["Close"]
    flags: list[tuple[int, str]] = []
    if c < r["sma50"] and p["Close"] >= p["sma50"]:
        flags.append((2, "50日線を下抜け"))
    if c < r["sma200"] and p["Close"] >= p["sma200"]:
        flags.append((3, "200日線を下抜け"))
    if r["sma50"] < r["sma200"] and p["sma50"] >= p["sma200"]:
        flags.append((3, "デッドクロス（50日線が200日線を下抜け）"))
    if r["st_dir"] < 0 and p["st_dir"] > 0:
        flags.append((2, "スーパートレンドが売り転換"))
    if d["rsi_bear_div"].tail(10).any() or d["macd_bear_div"].tail(10).any():
        flags.append((2, "弱気ダイバージェンス"))
    if r["dist_days"] >= 5:
        flags.append((2, f"売り抜け日が直近25日で{int(r['dist_days'])}回"))
    if r["gap_down"] and r["vol_ratio"] >= 1.5:
        flags.append((3, "出来高を伴う窓開け下落"))
    if c < r["dc_lo20"]:
        flags.append((2, "20日安値を割り込み"))
    if r["bear_engulf"] or r["evening_star"] or r["shooting_star"]:
        if c >= 0.95 * r["hi52"]:
            flags.append((2, "高値圏で天井示唆のローソク足"))
    if r["rsi"] >= 80:
        flags.append((1, f"RSI {r['rsi']:.0f}：過熱（急反落リスク）"))
    if c > r["bb_up"] and r["Close"] > r["sma50"] * 1.25:
        flags.append((1, "50日線から25%以上乖離（行き過ぎ）"))
    if bool(r.get("w_trend_dn", False)):
        flags.append((2, "週足が下降トレンド"))
    if r["macd_hist"] < 0 <= p["macd_hist"] and r["macd"] > 0:
        flags.append((1, "MACD デッドクロス（ゼロ線上）"))
    return flags
