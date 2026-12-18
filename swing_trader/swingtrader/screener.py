"""スクリーニング: 買いシグナル点灯 / 監視（もうすぐ点灯）/ 下落兆候（リスク）に分類。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .signals import score_frame
from .backtest import add_cross_section
from .strategies import STRATEGIES, build_frame, get_strategy, risk_flags


@dataclass
class ScreenResult:
    buy: pd.DataFrame
    watch: pd.DataFrame
    risk: pd.DataFrame
    all: pd.DataFrame


def screen(tickers: list[str], provider, bench_ticker: str | None = None,
           strategies: list[str] | None = None, holdings: list[str] | None = None,
           names: dict[str, str] | None = None) -> ScreenResult:
    strategies = strategies or list(STRATEGIES)
    names = names or {}
    holdings = set(holdings or [])
    bench = None
    if bench_ticker:
        try:
            bench = provider.history(bench_ticker, "1d")["Close"]
        except Exception:
            bench = None
    data = provider.history_many(tickers, "1d")
    frames = {t: build_frame(df, bench) for t, df in data.items() if df is not None and len(df) >= 260}
    frames = add_cross_section(frames)  # 監視リスト内のモメンタム順位
    rows = []
    for t in tickers:
        if t not in frames:
            continue
        d = frames[t]
        tfr = score_frame(d, "1d")
        r = d.iloc[-1]
        base = {
            "ticker": t, "name": names.get(t, ""), "date": str(d.index[-1])[:10],
            "close": round(float(r["Close"]), 2), "chg_%": round(float(r["Close"] / d["Close"].iloc[-2] - 1) * 100, 2),
            "score": tfr.score, "rsi": round(float(r["rsi"]), 1), "adx": round(float(r["adx"]), 1),
            "vol_ratio": round(float(r["vol_ratio"]), 2), "rs63": round(float(r["rs63"]), 1) if np.isfinite(r["rs63"]) else np.nan,
            "mom_pct": round(float(r["mom_pct"]) * 100) if np.isfinite(r.get("mom_pct", np.nan)) else np.nan,
            "weekly_up": bool(r.get("w_trend_up", False)), "holding": t in holdings,
        }
        buy, watch = [], []
        stops = {}
        for name in strategies:
            sig = get_strategy(name).signals(d).iloc[-1]
            if sig["entry"]:
                buy.append(name)
                stops[name] = (round(float(sig["stop"]), 2), round(float(sig["risk_pct"]), 2))
            elif sig["setup"]:
                watch.append(name)
        flags = risk_flags(d)
        risk_level = max([f[0] for f in flags], default=0)
        rows.append({
            **base,
            "buy": ",".join(buy), "watch": ",".join(watch),
            "stop": "; ".join(f"{k}:{v[0]}(-{v[1]}%)" for k, v in stops.items()),
            "risk_level": risk_level, "risks": " / ".join(m for _, m in sorted(flags, key=lambda x: -x[0])),
            "reasons": " / ".join(tfr.reasons_bull[:4]),
        })
    df = pd.DataFrame(rows)
    if df.empty:
        e = pd.DataFrame()
        return ScreenResult(e, e, e, e)
    buy = df[df["buy"] != ""].sort_values(["score", "rs63"], ascending=False)
    watch = df[(df["buy"] == "") & (df["watch"] != "")].sort_values("score", ascending=False)
    risk = df[(df["risk_level"] >= 2) | (df["holding"] & (df["risk_level"] >= 1))]
    risk = risk.sort_values(["holding", "risk_level", "score"], ascending=[False, False, True])
    return ScreenResult(buy, watch, risk, df.sort_values("score", ascending=False))


def format_screen(res: ScreenResult, max_rows: int = 20) -> str:
    L = []
    def block(title, df, cols):
        L.append(f"=== {title}（{len(df)}件）===")
        if df.empty:
            L.append("  該当なし")
        else:
            L.append(df[cols].head(max_rows).to_string(index=False))
        L.append("")
    block("★ 買いシグナル点灯", res.buy, ["ticker", "name", "close", "chg_%", "score", "buy", "stop", "rs63"])
    block("△ 監視（もうすぐ点灯しそう）", res.watch, ["ticker", "name", "close", "score", "watch", "rsi", "adx"])
    block("！ 下落兆候・リスク", res.risk, ["ticker", "name", "close", "holding", "risk_level", "risks"])
    return "\n".join(L)
