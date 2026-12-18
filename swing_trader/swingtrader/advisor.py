"""1銘柄のマルチタイムフレーム分析とエントリー／損切りアドバイス（テクニカルのみ）。"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import patterns as pat
from .data import INTRADAY
from .signals import TF_WEIGHTS, TFResult, combine, prepare, score_frame, score_label
from .strategies import STRATEGIES, build_frame, get_strategy, risk_flags

TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d", "1wk"]


@dataclass
class StrategyAdvice:
    name: str
    label: str
    horizon: str
    status: str               # BUY / WATCH / HOLD-OK / NONE
    mtf_score: float
    entry: float | None = None
    stop: float | None = None
    targets: list[float] = field(default_factory=list)
    risk_pct: float | None = None
    shares: int | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Analysis:
    ticker: str
    asof: str
    price: float
    tf: dict[str, TFResult]
    overall: float
    strategies: list[StrategyAdvice]
    risks: list[tuple[int, str]]
    levels: dict
    timing: list[str]

    @property
    def overall_label(self) -> str:
        return score_label(self.overall)


def _timing_notes(tf: dict[str, TFResult], frames: dict[str, pd.DataFrame]) -> list[str]:
    """短期足（5分〜1時間）からエントリータイミングの補助情報を作る。"""
    notes = []
    for t in ("1h", "15m", "5m"):
        if t not in frames or len(frames[t]) < 60:
            continue
        d = frames[t]
        r = d.iloc[-1]
        side = "上" if r["Close"] > r["vwap"] else "下"
        trend = "上昇" if r["ema20"] > r["ema50"] else "下降"
        notes.append(f"{t}: VWAP の{side}・EMA20/50 は{trend}配列・RSI {r['rsi']:.0f}（スコア {tf[t].score:+.0f}）")
    if "1h" in tf and "15m" in tf:
        if tf["1h"].score > 20 and tf["15m"].score > 0:
            notes.append("→ 短期足も上向き: 押し目を待たずに打診買いしやすい局面")
        elif tf["1h"].score < -20:
            notes.append("→ 1時間足が弱い: 日足が買いでも短期足の反転（VWAP 回復・EMA20 上抜け）を待つのが無難")
    return notes


def position_size(capital: float, risk_pct: float, entry: float, stop: float, lot: int = 1,
                  max_weight: float = 0.20) -> int:
    if entry <= stop:
        return 0
    n = capital * risk_pct / (entry - stop)
    n = min(n, capital * max_weight / entry)
    return int(n // lot * lot)


def analyze(ticker: str, provider, bench_ticker: str | None = None, capital: float = 1_000_000,
            risk_pct: float = 0.01, lot: int = 1, timeframes: list[str] | None = None) -> Analysis:
    timeframes = timeframes or TIMEFRAMES
    bench = None
    if bench_ticker:
        try:
            bench = provider.history(bench_ticker, "1d")["Close"]
        except Exception:
            bench = None
    frames: dict[str, pd.DataFrame] = {}
    tf: dict[str, TFResult] = {}
    for t in timeframes:
        try:
            raw = provider.history(ticker, t)
        except Exception as e:  # 取得失敗はスキップ
            tf[t] = TFResult(t, 0, 0, 0, 0, 0, warnings=[f"取得失敗: {e}"])
            continue
        if raw is None or len(raw) < 60:
            continue
        d = build_frame(raw, bench) if t == "1d" else prepare(raw, intraday=t in INTRADAY,
                                                                bench=bench if t == "1wk" else None)
        frames[t] = d
        tf[t] = score_frame(d, t)
    if "1d" not in frames:
        raise ValueError(f"{ticker}: 日足データが取得できません")
    daily = frames["1d"]
    price = float(daily["Close"].iloc[-1])
    asof = str(daily.index[-1])[:16]

    advices = []
    for name in STRATEGIES:
        st = get_strategy(name)
        sig = st.signals(daily).iloc[-1]
        mtf = combine(tf, TF_WEIGHTS[name])
        status = "BUY" if sig["entry"] else ("WATCH" if sig["setup"] else "NONE")
        if status == "BUY" and mtf < 0:
            status = "WATCH"  # 上位足と矛盾する場合は監視に格下げ
        adv = StrategyAdvice(name, st.label, st.horizon, status, mtf)
        stop = float(sig["stop"]) if np.isfinite(sig["stop"]) else None
        if stop is None:
            atr = float(daily["atr"].iloc[-1])
            stop = price - 2 * atr
        adv.entry, adv.stop = round(price, 2), round(stop, 2)
        risk = price - stop
        adv.risk_pct = round(risk / price * 100, 2)
        adv.targets = [round(price + k * risk, 2) for k in (1.5, 2, 3)]
        adv.shares = position_size(capital, risk_pct, price, stop, lot)
        if status == "BUY":
            adv.notes.append("シグナル点灯: 翌営業日の寄り付き〜押し目で買い。終値ベースでストップ割れなら撤退")
        elif status == "WATCH":
            adv.notes.append("条件が整いつつある: 反転確認（前日高値超え・MACD 好転など）を待つ")
        if bool(sig["exit"]):
            adv.notes.append("保有中なら手仕舞いシグナル点灯中")
        if st.trail_atr:
            adv.notes.append(f"利確はトレーリング（最高値 − {st.trail_atr:g}×ATR）でトレンドに乗る")
        elif st.target_r:
            adv.notes.append(f"利確目標 {st.target_r:g}R、最大 {st.max_hold} 日で時間切れ決済")
        advices.append(adv)

    levels = pat.support_resistance(daily)
    levels["fibonacci"] = pat.fibonacci(daily)
    r = daily.iloc[-1]
    levels["pivot"] = {k: round(float(r[k]), 2) for k in ("pivot_s2", "pivot_s1", "pivot", "pivot_r1", "pivot_r2")}
    levels["hi52"], levels["lo52"] = float(r["hi52"]), float(r["lo52"])
    risks = sorted(risk_flags(daily), key=lambda x: -x[0])
    overall = combine(tf, TF_WEIGHTS["default"])
    return Analysis(ticker, asof, price, tf, overall, advices, risks, levels, _timing_notes(tf, frames))


def format_report(a: Analysis) -> str:
    L = []
    L.append(f"■ {a.ticker}  終値 {a.price:,.2f}  （{a.asof} 時点）")
    L.append(f"総合判定: {a.overall_label}（スコア {a.overall:+.1f} / ±100）")
    L.append("")
    L.append("【時間足別】")
    for t in TIMEFRAMES:
        if t in a.tf and a.tf[t].last:
            r = a.tf[t]
            L.append(f"  {t:>4}: {r.label:<5} {r.score:+6.1f}  (トレンド {r.trend:+.0f} / モメンタム {r.momentum:+.0f}"
                     f" / 出来高 {r.volume:+.0f} / パターン {r.pattern:+.0f})")
    d = a.tf.get("1d")
    if d:
        L.append("")
        L.append("【日足の根拠】")
        for s in d.reasons_bull:
            L.append(f"  ＋ {s}")
        for s in d.reasons_bear:
            L.append(f"  － {s}")
        for s in d.warnings:
            L.append(f"  ！ {s}")
    L.append("")
    L.append("【戦略別アドバイス】")
    for s in a.strategies:
        mark = {"BUY": "★買いシグナル", "WATCH": "△監視", "NONE": "－対象外"}[s.status]
        L.append(f"  {s.label}（{s.horizon}）: {mark}  MTF {s.mtf_score:+.1f}")
        if s.status != "NONE":
            L.append(f"     エントリー目安 {s.entry:,.2f} / 損切り {s.stop:,.2f}（-{s.risk_pct:.1f}%）"
                     f" / 目標 {' / '.join(f'{x:,.2f}' for x in s.targets)}（1.5R/2R/3R）")
            L.append(f"     推奨株数 {s.shares:,} 株（許容損失・1銘柄の上限 20% から計算）")
        for n in s.notes:
            L.append(f"     ・{n}")
    if a.timing:
        L.append("")
        L.append("【短期足タイミング】")
        L += [f"  {n}" for n in a.timing]
    L.append("")
    L.append("【リスク・下落兆候】")
    if a.risks:
        for lv, msg in a.risks:
            L.append(f"  {'!' * lv:<3} {msg}")
    else:
        L.append("  目立った下落兆候なし")
    L.append("")
    L.append("【主要な価格水準】")
    lv = a.levels
    L.append("  抵抗線: " + (", ".join(f"{p:,.2f}({n})" for p, n in lv["resistance"]) or "なし"))
    L.append("  支持線: " + (", ".join(f"{p:,.2f}({n})" for p, n in lv["support"]) or "なし"))
    L.append("  ピボット: " + ", ".join(f"{k}={v:,.2f}" for k, v in lv["pivot"].items()))
    fib = lv["fibonacci"]
    L.append(f"  フィボナッチ({fib['direction']}): " + ", ".join(f"{k}={v:,.2f}" for k, v in fib["levels"].items()))
    L.append(f"  52週高値 {lv['hi52']:,.2f} / 52週安値 {lv['lo52']:,.2f}")
    L.append("")
    L.append("※ テクニカル指標のみに基づく機械的な判定です。最終判断はご自身で行ってください。")
    return "\n".join(L)
