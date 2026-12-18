"""Plotly チャート（ローソク足＋指標、バックテスト資産曲線）。"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

UP, DOWN = "#26a69a", "#ef5350"


def price_chart(d: pd.DataFrame, title: str = "", signals: pd.DataFrame | None = None,
                show_ichimoku: bool = False, bars: int = 250) -> go.Figure:
    d = d.tail(bars)
    fig = make_subplots(rows=4, cols=1, shared_xaxes=True, vertical_spacing=0.02,
                        row_heights=[0.55, 0.15, 0.15, 0.15])
    fig.add_trace(go.Candlestick(x=d.index, open=d["Open"], high=d["High"], low=d["Low"], close=d["Close"],
                                 increasing_line_color=UP, decreasing_line_color=DOWN, name="価格"), 1, 1)
    for col, color in (("ema20", "#f9a825"), ("ema50", "#1e88e5"), ("sma200", "#6d4c41")):
        if col in d:
            fig.add_trace(go.Scatter(x=d.index, y=d[col], name=col.upper(), line=dict(width=1.2, color=color)), 1, 1)
    if "bb_up" in d:
        fig.add_trace(go.Scatter(x=d.index, y=d["bb_up"], name="BB+2σ", line=dict(width=0.8, color="#9e9e9e", dash="dot")), 1, 1)
        fig.add_trace(go.Scatter(x=d.index, y=d["bb_lo"], name="BB-2σ", line=dict(width=0.8, color="#9e9e9e", dash="dot")), 1, 1)
    if "supertrend" in d:
        fig.add_trace(go.Scatter(x=d.index, y=d["supertrend"].where(d["st_dir"] > 0), name="SuperTrend↑",
                                 line=dict(width=1, color=UP)), 1, 1)
        fig.add_trace(go.Scatter(x=d.index, y=d["supertrend"].where(d["st_dir"] < 0), name="SuperTrend↓",
                                 line=dict(width=1, color=DOWN)), 1, 1)
    if show_ichimoku and "ichi_span_a" in d:
        fig.add_trace(go.Scatter(x=d.index, y=d["ichi_span_a"], name="先行A", line=dict(width=0.5, color="#81c784")), 1, 1)
        fig.add_trace(go.Scatter(x=d.index, y=d["ichi_span_b"], name="先行B", fill="tonexty",
                                 fillcolor="rgba(129,199,132,0.15)", line=dict(width=0.5, color="#e57373")), 1, 1)
    if signals is not None:
        s = signals.reindex(d.index)
        e = s[s["entry"].fillna(False).astype(bool)]
        if not e.empty:
            fig.add_trace(go.Scatter(x=e.index, y=d.loc[e.index, "Low"] * 0.98, mode="markers", name="買いシグナル",
                                     marker=dict(symbol="triangle-up", size=11, color="#00c853")), 1, 1)
        x = s[s["exit"].fillna(False).astype(bool)]
        if not x.empty:
            fig.add_trace(go.Scatter(x=x.index, y=d.loc[x.index, "High"] * 1.02, mode="markers", name="手仕舞い",
                                     marker=dict(symbol="triangle-down", size=9, color="#d50000")), 1, 1)
    colors = [UP if c >= o else DOWN for o, c in zip(d["Open"], d["Close"])]
    fig.add_trace(go.Bar(x=d.index, y=d["Volume"], marker_color=colors, name="出来高", showlegend=False), 2, 1)
    if "rsi" in d:
        fig.add_trace(go.Scatter(x=d.index, y=d["rsi"], name="RSI", line=dict(color="#7e57c2")), 3, 1)
        for lv in (30, 70):
            fig.add_hline(y=lv, line=dict(width=0.6, dash="dot", color="gray"), row=3, col=1)
    if "macd" in d:
        fig.add_trace(go.Bar(x=d.index, y=d["macd_hist"], name="MACD hist",
                             marker_color=[UP if v >= 0 else DOWN for v in d["macd_hist"].fillna(0)]), 4, 1)
        fig.add_trace(go.Scatter(x=d.index, y=d["macd"], name="MACD", line=dict(width=1, color="#1e88e5")), 4, 1)
        fig.add_trace(go.Scatter(x=d.index, y=d["macd_sig"], name="Signal", line=dict(width=1, color="#fb8c00")), 4, 1)
    fig.update_layout(title=title, height=850, xaxis_rangeslider_visible=False, template="plotly_white",
                      legend=dict(orientation="h", y=1.02, x=0), margin=dict(l=40, r=20, t=60, b=20))
    # 土日・夜間の空白を詰める（日足のみ）
    if len(d) > 2 and (d.index[1] - d.index[0]) >= pd.Timedelta(days=1):
        fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])])
    return fig


def equity_chart(res, title: str = "") -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.04)
    fig.add_trace(go.Scatter(x=res.equity.index, y=res.equity, name=f"戦略 ({res.strategy})",
                             line=dict(color="#1e88e5", width=2)), 1, 1)
    if res.benchmark is not None:
        fig.add_trace(go.Scatter(x=res.benchmark.index, y=res.benchmark, name="ベンチマーク (B&H)",
                                 line=dict(color="#9e9e9e", width=1.5)), 1, 1)
    dd = (res.equity / res.equity.cummax() - 1) * 100
    fig.add_trace(go.Scatter(x=dd.index, y=dd, name="ドローダウン %", fill="tozeroy",
                             line=dict(color=DOWN, width=1)), 2, 1)
    if res.benchmark is not None:
        bdd = (res.benchmark / res.benchmark.cummax() - 1) * 100
        fig.add_trace(go.Scatter(x=bdd.index, y=bdd, name="B&H ドローダウン %", line=dict(color="#9e9e9e", width=1)), 2, 1)
    fig.update_layout(title=title, height=600, template="plotly_white", legend=dict(orientation="h", y=1.05))
    return fig
