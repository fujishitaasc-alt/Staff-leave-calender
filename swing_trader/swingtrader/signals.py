"""時間足ごとのテクニカル・スコアリングとマルチタイムフレーム合成。

スコアは -100（強い売り）〜 +100（強い買い）。トレンド・モメンタム・出来高・
パターンの 4 区分を合算し、根拠（日本語）を一緒に返す。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import indicators as ind
from . import patterns as pat


@dataclass
class TFResult:
    timeframe: str
    score: float
    trend: float
    momentum: float
    volume: float
    pattern: float
    reasons_bull: list[str] = field(default_factory=list)
    reasons_bear: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    last: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return score_label(self.score)


def score_label(s: float) -> str:
    if s >= 50:
        return "強気"
    if s >= 20:
        return "やや強気"
    if s > -20:
        return "中立"
    if s > -50:
        return "やや弱気"
    return "弱気"


def _v(row: pd.Series, key: str) -> float:
    x = row.get(key, np.nan)
    try:
        return float(x)
    except (TypeError, ValueError):
        return np.nan


def prepare(df: pd.DataFrame, intraday: bool = False, bench: pd.Series | None = None) -> pd.DataFrame:
    """指標＋パターン＋ダイバージェンスを付与。"""
    ppy = 252 if not intraday else 252 * 7
    out = ind.add_all(df, intraday=intraday, bench=bench, periods_per_year=ppy)
    out = out.join(pat.candle_patterns(out))
    out = out.join(pat.divergence(out["Close"], out["rsi"]).rename(
        columns={"bull_div": "rsi_bull_div", "bear_div": "rsi_bear_div"}))
    out = out.join(pat.divergence(out["Close"], out["macd_hist"]).rename(
        columns={"bull_div": "macd_bull_div", "bear_div": "macd_bear_div"}))
    out["dist_days"] = pat.distribution_days(out)
    return out


def score_frame(d: pd.DataFrame, timeframe: str) -> TFResult:
    """prepare 済み DataFrame の最新足を採点。"""
    if len(d) < 60:
        return TFResult(timeframe, 0, 0, 0, 0, 0, warnings=["データ不足のため判定不可"])
    r, p = d.iloc[-1], d.iloc[-2]
    c = _v(r, "Close")
    bull, bear, warn = [], [], []

    # ---------------- トレンド（最大 ±40）
    t = 0.0
    e20, e50, s200 = _v(r, "ema20"), _v(r, "ema50"), _v(r, "sma200")
    if c > e20:
        t += 5
    else:
        t -= 5
    if c > e50:
        t += 5
    else:
        t -= 5
    if not np.isnan(s200):
        if c > s200:
            t += 6; bull.append("200本移動平均の上（長期上昇基調）")
        else:
            t -= 6; bear.append("200本移動平均の下（長期下降基調）")
    if e20 > e50:
        t += 4
    else:
        t -= 4
    if _v(r, "sma50") > _v(d.iloc[-11], "sma50"):
        t += 3
    else:
        t -= 3
    a, pdi, mdi = _v(r, "adx"), _v(r, "pdi"), _v(r, "mdi")
    if a >= 20:
        if pdi > mdi:
            t += 6; bull.append(f"ADX {a:.0f}・+DI 優勢（上昇トレンドに強さ）")
        else:
            t -= 6; bear.append(f"ADX {a:.0f}・-DI 優勢（下降トレンドに強さ）")
    span_a, span_b = _v(r, "ichi_span_a"), _v(r, "ichi_span_b")
    if not np.isnan(span_a) and not np.isnan(span_b):
        top, bot = max(span_a, span_b), min(span_a, span_b)
        if c > top:
            t += 4; bull.append("一目均衡表: 雲の上")
        elif c < bot:
            t -= 4; bear.append("一目均衡表: 雲の下")
        else:
            warn.append("一目均衡表: 雲の中（方向感なし）")
        if _v(r, "ichi_tenkan") > _v(r, "ichi_kijun"):
            t += 2
        else:
            t -= 2
    if _v(r, "st_dir") > 0:
        t += 3
        if _v(p, "st_dir") < 0:
            bull.append("スーパートレンドが上昇転換")
    else:
        t -= 3
        if _v(p, "st_dir") > 0:
            bear.append("スーパートレンドが下落転換")
    if _v(r, "psar_up") > 0:
        t += 2
    else:
        t -= 2
    t = float(np.clip(t, -40, 40))

    # ---------------- モメンタム（最大 ±30）
    m = 0.0
    rsi = _v(r, "rsi")
    if 50 <= rsi < 70:
        m += 6
    elif rsi >= 70:
        m += 2; warn.append(f"RSI {rsi:.0f}：買われ過ぎ圏（高値掴み注意）")
    elif 30 < rsi < 50:
        m -= 4
    elif rsi <= 30:
        m -= 2; warn.append(f"RSI {rsi:.0f}：売られ過ぎ圏（リバウンド候補だが下降中）")
    h, hp = _v(r, "macd_hist"), _v(p, "macd_hist")
    if h > 0:
        m += 5
    else:
        m -= 5
    if h > hp:
        m += 3
    else:
        m -= 3
    if hp <= 0 < h:
        bull.append("MACD がシグナルを上抜け（ゴールデンクロス）")
    if hp >= 0 > h:
        bear.append("MACD がシグナルを下抜け（デッドクロス）")
    k, dd = _v(r, "stoch_k"), _v(r, "stoch_d")
    if k > dd:
        m += 3
    else:
        m -= 3
    if k < 20 and _v(p, "stoch_k") <= _v(p, "stoch_d") and k > dd:
        bull.append("ストキャスが売られ過ぎ圏で上向きクロス")
    if k > 80 and _v(p, "stoch_k") >= _v(p, "stoch_d") and k < dd:
        bear.append("ストキャスが買われ過ぎ圏で下向きクロス")
    cci = _v(r, "cci")
    if cci > 100:
        m += 3
    elif cci < -100:
        m -= 3
    if _v(r, "roc12") > 0:
        m += 3
    else:
        m -= 3
    if _v(r, "tsi") > 0:
        m += 2
    else:
        m -= 2
    m = float(np.clip(m, -30, 30))

    # ---------------- 出来高（最大 ±15）
    v = 0.0
    if _v(r, "obv") > _v(r, "obv_ema20"):
        v += 4
    else:
        v -= 4
    cmf = _v(r, "cmf")
    if cmf > 0.05:
        v += 4; bull.append(f"CMF {cmf:+.2f}：資金流入")
    elif cmf < -0.05:
        v -= 4; bear.append(f"CMF {cmf:+.2f}：資金流出")
    mfi = _v(r, "mfi")
    if mfi > 80:
        warn.append(f"MFI {mfi:.0f}：過熱")
    elif mfi < 20:
        warn.append(f"MFI {mfi:.0f}：売られ過ぎ")
    vr = _v(r, "vol_ratio")
    if vr >= 1.5:
        if c > _v(p, "Close"):
            v += 5; bull.append(f"出来高 {vr:.1f} 倍を伴う上昇")
        else:
            v -= 5; bear.append(f"出来高 {vr:.1f} 倍を伴う下落")
    if c > _v(r, "vwap"):
        v += 2
    else:
        v -= 2
    if _v(r, "dist_days") >= 5:
        v -= 3; bear.append(f"直近25本で売り抜け日 {int(_v(r, 'dist_days'))} 回")
    v = float(np.clip(v, -15, 15))

    # ---------------- パターン（最大 ±15）。直近3本以内の発生を評価
    q = 0.0
    recent = d.tail(3)
    for name in pat.BULLISH:
        if recent[name].any():
            q += 4; bull.append(f"ローソク足: {pat.JP_NAMES[name]}")
    for name in pat.BEARISH:
        if recent[name].any():
            q -= 4; bear.append(f"ローソク足: {pat.JP_NAMES[name]}")
    look = d.tail(10)
    if look["rsi_bull_div"].any() or look["macd_bull_div"].any():
        q += 5; bull.append("強気ダイバージェンス（価格安値更新・オシレーター切り上げ）")
    if look["rsi_bear_div"].any() or look["macd_bear_div"].any():
        q -= 5; bear.append("弱気ダイバージェンス（価格高値更新・オシレーター切り下げ）")
    if bool(r.get("squeeze", False)):
        warn.append("ボリンジャー・スクイーズ中（大きく動く前兆。放れた方向に注目）")
    elif bool(p.get("squeeze", False)):
        if c > _v(r, "bb_mid"):
            q += 4; bull.append("スクイーズが上方向に解放")
        else:
            q -= 4; bear.append("スクイーズが下方向に解放")
    dc = _v(r, "dc_hi20")
    if c > dc:
        q += 3; bull.append("20本高値をブレイク")
    if c < _v(r, "dc_lo20"):
        q -= 3; bear.append("20本安値を割り込み")
    q = float(np.clip(q, -15, 15))

    score = float(np.clip(t + m + v + q, -100, 100))
    last = {k_: _v(r, k_) for k_ in ("Close", "rsi", "adx", "macd_hist", "atr", "natr", "ema20", "ema50",
                                     "sma200", "bb_up", "bb_lo", "vwap", "stoch_k", "cmf", "mfi")}
    return TFResult(timeframe, round(score, 1), t, m, v, q, bull, bear, warn, last)


# 戦略ごとの時間足ウェイト
TF_WEIGHTS = {
    "short_swing": {"1wk": 0.15, "1d": 0.40, "4h": 0.20, "1h": 0.15, "15m": 0.10},
    "medium_swing": {"1wk": 0.30, "1d": 0.45, "4h": 0.15, "1h": 0.10},
    "position": {"1wk": 0.50, "1d": 0.45, "4h": 0.05},
    "momentum": {"1wk": 0.50, "1d": 0.45, "4h": 0.05},
    "default": {"1wk": 0.25, "1d": 0.40, "4h": 0.15, "1h": 0.10, "15m": 0.05, "5m": 0.05},
}


def combine(results: dict[str, TFResult], weights: dict[str, float]) -> float:
    tot = wsum = 0.0
    for tf, w in weights.items():
        if tf in results and results[tf].last:
            tot += results[tf].score * w
            wsum += w
    return round(tot / wsum, 1) if wsum else 0.0
