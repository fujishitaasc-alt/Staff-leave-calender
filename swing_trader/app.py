"""ダッシュボード:  streamlit run app.py
（合成データで試す場合:  streamlit run app.py -- --offline）"""
from __future__ import annotations

import sys

import pandas as pd
import streamlit as st

from swingtrader import notify
from swingtrader.advisor import TIMEFRAMES, analyze
from swingtrader.backtest import BTConfig, compare_strategies, prepare_frames, run_backtest
from swingtrader.charts import equity_chart, price_chart
from swingtrader.cli import load_config
from swingtrader.data import INTRADAY, get_provider
from swingtrader.screener import screen
from swingtrader.signals import prepare
from swingtrader.strategies import STRATEGIES, build_frame, get_strategy

OFFLINE = "--offline" in sys.argv
st.set_page_config(page_title="Swing Trader", layout="wide")
cfg = load_config(None)
provider = get_provider(OFFLINE)
acc = cfg.get("account", {})
lists = cfg.get("watchlists", {})

st.sidebar.title("Swing Trader")
if OFFLINE:
    st.sidebar.warning("オフライン（合成データ）モード：売買判断には使えません")
wl_name = st.sidebar.selectbox("監視リスト", list(lists))
wl = lists.get(wl_name, {})
bench_t = st.sidebar.text_input("ベンチマーク", wl.get("benchmark", ""))
capital = st.sidebar.number_input("運用資金", value=float(acc.get("capital", 1_000_000)), step=100_000.0)
risk = st.sidebar.slider("1トレードの許容損失（資金比 %）", 0.25, 3.0, float(acc.get("risk_per_trade", 0.01)) * 100, 0.25) / 100
lot = st.sidebar.number_input("売買単位", value=int(acc.get("lot_size", 1)), step=1)
names = {str(k): v for k, v in (wl.get("tickers") or {}).items()}

tab1, tab2, tab3 = st.tabs(["個別分析", "スクリーニング", "バックテスト"])

# ------------------------------------------------------------------ 個別分析
with tab1:
    c1, c2, c3 = st.columns([2, 1, 1])
    opts = list(names) + ["（直接入力）"]
    pick = c1.selectbox("銘柄", opts, format_func=lambda t: f"{t} {names.get(t, '')}")
    ticker = c1.text_input("ティッカー（例: 7203.T, AAPL）", "") if pick == "（直接入力）" else pick
    tf = c2.selectbox("チャートの足", TIMEFRAMES, index=4)
    strat = c3.selectbox("シグナル表示する戦略", list(STRATEGIES), index=1)
    ichi = c3.checkbox("一目均衡表を表示")
    if ticker and st.button("分析する", type="primary"):
        with st.spinner("データ取得・分析中..."):
            try:
                a = analyze(ticker, provider, bench_t or None, capital, risk, lot)
            except Exception as e:
                st.error(str(e))
                st.stop()
        m1, m2, m3 = st.columns(3)
        m1.metric("終値", f"{a.price:,.2f}", help=a.asof)
        m2.metric("総合判定", a.overall_label, f"{a.overall:+.1f}")
        m3.metric("リスク警告", f"{len(a.risks)} 件")
        st.subheader("時間足別スコア")
        st.dataframe(pd.DataFrame([{"足": t, "判定": r.label, "スコア": r.score, "トレンド": r.trend,
                                    "モメンタム": r.momentum, "出来高": r.volume, "パターン": r.pattern}
                                   for t, r in a.tf.items() if r.last]), hide_index=True, width="stretch")
        st.subheader("戦略別アドバイス")
        for s in a.strategies:
            icon = {"BUY": "🟢 買いシグナル", "WATCH": "🟡 監視", "NONE": "⚪ 対象外"}[s.status]
            with st.expander(f"{icon}　{s.label}（{s.horizon}）  MTF {s.mtf_score:+.1f}", expanded=s.status != "NONE"):
                if s.status != "NONE":
                    cc = st.columns(4)
                    cc[0].metric("エントリー目安", f"{s.entry:,.2f}")
                    cc[1].metric("損切り", f"{s.stop:,.2f}", f"-{s.risk_pct:.1f}%", delta_color="inverse")
                    cc[2].metric("目標 (2R / 3R)", f"{s.targets[1]:,.2f} / {s.targets[2]:,.2f}")
                    cc[3].metric("推奨株数", f"{s.shares:,}")
                for n in s.notes:
                    st.write("・" + n)
        cA, cB = st.columns(2)
        with cA:
            st.subheader("根拠（日足）")
            d1 = a.tf.get("1d")
            if d1:
                for s in d1.reasons_bull:
                    st.markdown(f":green[＋ {s}]")
                for s in d1.reasons_bear:
                    st.markdown(f":red[－ {s}]")
                for s in d1.warnings:
                    st.markdown(f":orange[！ {s}]")
            st.subheader("短期足タイミング")
            for n in a.timing:
                st.write(n)
        with cB:
            st.subheader("リスク・下落兆候")
            if a.risks:
                for lv, msg in a.risks:
                    st.markdown(f"{'🔴' if lv >= 3 else '🟠' if lv == 2 else '🟡'} {msg}")
            else:
                st.write("目立った下落兆候なし")
            st.subheader("主要な価格水準")
            lv = a.levels
            st.write("抵抗線: " + ", ".join(f"{p:,.2f}" for p, _ in lv["resistance"]))
            st.write("支持線: " + ", ".join(f"{p:,.2f}" for p, _ in lv["support"]))
            st.write("ピボット: " + ", ".join(f"{k}={v:,.2f}" for k, v in lv["pivot"].items()))
            st.write(f"52週高値 {lv['hi52']:,.2f} / 安値 {lv['lo52']:,.2f}")
        raw = provider.history(ticker, tf)
        if tf == "1d":
            bc = provider.history(bench_t, "1d")["Close"] if bench_t else None
            d = build_frame(raw, bc)
            sig = get_strategy(strat).signals(d)
        else:
            d = prepare(raw, intraday=tf in INTRADAY)
            sig = None
        st.plotly_chart(price_chart(d, f"{ticker} {tf}", sig, ichi), width="stretch")
        st.caption("テクニカル指標のみに基づく機械的な判定です。最終判断はご自身で行ってください。")

# ------------------------------------------------------------------ スクリーニング
with tab2:
    strats = st.multiselect("対象戦略", list(STRATEGIES), default=list(STRATEGIES))
    send = st.checkbox("新規シグナルを通知する（環境変数の送信先へ）")
    if st.button("スクリーニング実行", type="primary"):
        with st.spinner(f"{len(names)} 銘柄をスキャン中..."):
            res = screen(list(names), provider, bench_t or None, strats, cfg.get("holdings"), names)
        st.subheader(f"🟢 買いシグナル点灯（{len(res.buy)}）")
        st.dataframe(res.buy, hide_index=True, width="stretch")
        st.subheader(f"🟡 監視：もうすぐ点灯しそう（{len(res.watch)}）")
        st.dataframe(res.watch, hide_index=True, width="stretch")
        st.subheader(f"🔴 下落兆候・リスク（{len(res.risk)}）")
        st.dataframe(res.risk, hide_index=True, width="stretch")
        if send:
            ch = [c for c in cfg.get("notify", {}).get("channels", []) if c != "console"]
            st.info(f"通知: {notify.notify_screen(res, ch) or '新規なし/送信先未設定'}")

# ------------------------------------------------------------------ バックテスト
with tab3:
    b = cfg.get("backtest", {})
    c1, c2, c3 = st.columns(3)
    strat_bt = c1.selectbox("戦略", list(STRATEGIES) + ["全戦略を比較"])
    start = c2.text_input("開始日", b.get("start", "2016-01-01"))
    maxpos = c3.number_input("最大同時保有数", value=int(b.get("max_positions", 5)), min_value=1)
    mf = c3.checkbox("マーケットフィルター（指数が200日線の下では新規買いしない）", value=b.get("market_filter", True))
    if st.button("バックテスト実行", type="primary"):
        with st.spinner("データ取得・計算中..."):
            data = provider.history_many(list(names), "1d", period=None if OFFLINE else "max")
            bench = provider.history(bench_t, "1d", period=None if OFFLINE else "max") if bench_t else None
            frames = prepare_frames(data, bench)
            cfg_bt = BTConfig(capital, risk, maxpos, b.get("max_weight", 0.25), b.get("commission", 0.0005),
                              b.get("slippage", 0.0005), lot, mf, start or None, None)
            if strat_bt == "全戦略を比較":
                st.dataframe(compare_strategies(frames, bench, cfg_bt), width="stretch")
            else:
                res = run_backtest(frames, get_strategy(strat_bt), cfg_bt, bench)
                m, bm = res.metrics, res.bench_metrics
                cc = st.columns(5)
                cc[0].metric("CAGR", f"{m.get('cagr_%', 0):.2f}%", f"{m.get('excess_cagr_%', 0):+.2f}% vs 指数")
                cc[1].metric("最大DD", f"{m.get('max_drawdown_%', 0):.1f}%", f"指数 {bm.get('max_drawdown_%', 0):.1f}%",
                             delta_color="off")
                cc[2].metric("シャープ", f"{m.get('sharpe', 0):.2f}", f"指数 {bm.get('sharpe', 0):.2f}", delta_color="off")
                cc[3].metric("勝率", f"{m.get('win_rate_%', 0):.1f}%", f"PF {m.get('profit_factor', 0):.2f}",
                             delta_color="off")
                cc[4].metric("取引数", f"{m.get('trades', 0)}", f"平均 {m.get('avg_hold_days', 0):.0f} 日",
                             delta_color="off")
                st.plotly_chart(equity_chart(res, f"{strat_bt} vs {bench_t}"), width="stretch")
                cA, cB = st.columns(2)
                cA.subheader("年別リターン(%)")
                cA.dataframe(res.yearly(), width="stretch")
                cB.subheader("全指標")
                cB.dataframe(pd.DataFrame({"戦略": pd.Series(m), "指数": pd.Series(bm)}), width="stretch")
                st.subheader("取引履歴")
                tr = res.trades.copy()
                if not tr.empty:
                    tr["entry_date"] = tr["entry_date"].dt.date
                    tr["exit_date"] = tr["exit_date"].dt.date
                st.dataframe(tr, hide_index=True, width="stretch")
