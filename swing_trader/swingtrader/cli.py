"""コマンドライン:

  python -m swingtrader analyze 7203.T [--bench 1306.T]
  python -m swingtrader screen --list jp_core [--notify]
  python -m swingtrader backtest --list jp_core --strategy medium_swing
  python -m swingtrader compare  --list jp_core
  python -m swingtrader walkforward --list jp_core --strategy position
  python -m swingtrader watch --list jp_core           # 定期スクリーニング＋通知
  python -m swingtrader chart 7203.T --strategy short_swing

--offline を付けると合成データで動作確認できる（売買判断には使わない）。
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from . import notify
from .advisor import analyze, format_report
from .backtest import BTConfig, compare_strategies, prepare_frames, run_backtest, walk_forward
from .data import get_provider
from .screener import format_screen, screen
from .signals import prepare
from .strategies import STRATEGIES, build_frame, get_strategy

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def load_config(path: str | None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}


def resolve_universe(args, cfg) -> tuple[list[str], dict, str | None]:
    names: dict = {}
    bench = getattr(args, "bench", None)
    if getattr(args, "tickers", None):
        tickers = args.tickers
    else:
        wl = cfg.get("watchlists", {}).get(args.list)
        if not wl:
            sys.exit(f"監視リスト '{args.list}' が config.yaml にありません")
        names = {str(k): v for k, v in (wl.get("tickers") or {}).items()}
        tickers = list(names)
        bench = bench or wl.get("benchmark")
    return tickers, names, bench


def bt_config(args, cfg) -> BTConfig:
    b = cfg.get("backtest", {})
    acc = cfg.get("account", {})
    return BTConfig(
        initial_capital=acc.get("capital", 1_000_000), risk_per_trade=acc.get("risk_per_trade", 0.01),
        max_positions=args.max_positions or b.get("max_positions", 5), max_weight=b.get("max_weight", 0.25),
        commission=b.get("commission", 0.0005), slippage=b.get("slippage", 0.0005),
        lot_size=acc.get("lot_size", 1), market_filter=not args.no_market_filter and b.get("market_filter", True),
        start=args.start or b.get("start"), end=args.end,
    )


def _load_bt_data(args, cfg, provider):
    tickers, _, bench_t = resolve_universe(args, cfg)
    print(f"データ取得中: {len(tickers)} 銘柄 + ベンチマーク {bench_t} ...")
    data = provider.history_many(tickers, "1d", period="max" if not args.offline else None)
    bench = provider.history(bench_t, "1d", period="max" if not args.offline else None) if bench_t else None
    frames = prepare_frames(data, bench)
    print(f"  有効銘柄 {len(frames)} / {len(tickers)}")
    return frames, bench, bench_t


def cmd_analyze(args, cfg, provider):
    acc = cfg.get("account", {})
    for t in args.tickers:
        a = analyze(t, provider, args.bench, acc.get("capital", 1_000_000), acc.get("risk_per_trade", 0.01),
                    acc.get("lot_size", 1))
        print(format_report(a))
        print()


def cmd_screen(args, cfg, provider):
    tickers, names, bench = resolve_universe(args, cfg)
    res = screen(tickers, provider, bench, args.strategies or cfg.get("screen_strategies"), cfg.get("holdings"), names)
    print(format_screen(res))
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"screen_{args.list or 'custom'}_{datetime.now():%Y%m%d_%H%M}.csv"
    res.all.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"全結果: {out}")
    if args.notify:
        ch = cfg.get("notify", {}).get("channels")
        sent = notify.notify_screen(res, [c for c in ch if c != "console"] if ch else None)
        print(f"通知送信: {sent or '新規シグナルなし/送信先未設定'}")
    return res


def cmd_backtest(args, cfg, provider):
    frames, bench, bench_t = _load_bt_data(args, cfg, provider)
    st = get_strategy(args.strategy)
    res = run_backtest(frames, st, bt_config(args, cfg), bench)
    print(f"\n=== バックテスト: {st.label}（{st.horizon}） vs {bench_t} ===")
    print(f"期間: {res.equity.index[0]:%Y-%m-%d} 〜 {res.equity.index[-1]:%Y-%m-%d}")
    if res.metrics.get("warnings"):
        print(f"⚠ {res.metrics.pop('warnings')}")
    rows = pd.DataFrame({"戦略": pd.Series(res.metrics), "ベンチマーク": pd.Series(res.bench_metrics)})
    print(rows.to_string())
    print("\n年別リターン(%)")
    print(res.yearly().to_string())
    REPORTS.mkdir(exist_ok=True)
    stamp = f"{args.strategy}_{datetime.now():%Y%m%d_%H%M}"
    if not res.trades.empty:
        res.trades.to_csv(REPORTS / f"trades_{stamp}.csv", index=False, encoding="utf-8-sig")
        print(f"\n決済理由: {res.trades['reason'].value_counts().to_dict()}")
    from .charts import equity_chart
    equity_chart(res, f"{st.label} vs {bench_t}").write_html(REPORTS / f"equity_{stamp}.html")
    print(f"レポート: {REPORTS / f'equity_{stamp}.html'}")


def cmd_compare(args, cfg, provider):
    frames, bench, bench_t = _load_bt_data(args, cfg, provider)
    out = compare_strategies(frames, bench, bt_config(args, cfg))
    if "warnings" in out:
        w = out["warnings"].dropna()
        if len(w):
            print(f"⚠ {w.iloc[0]}")
        out = out.drop(columns="warnings")
    cols = ["cagr_%", "excess_cagr_%", "sharpe", "sortino", "max_drawdown_%", "trades", "win_rate_%",
            "profit_factor", "expectancy_R", "avg_hold_days", "exposure_%"]
    print(out[[c for c in cols if c in out]].to_string())


def cmd_walkforward(args, cfg, provider):
    frames, bench, _ = _load_bt_data(args, cfg, provider)
    grids = {
        "short_swing": {"rsi2_th": [5, 10, 15], "target_r": [1.5, 2.0, 3.0]},
        "medium_swing": {"trail_atr": [2.5, 3.0, 4.0], "adx_th": [15, 20]},
        "position": {"trail_atr": [4.0, 5.0, 6.0], "vol_th": [1.2, 1.5]},
        "momentum": {"entry_pct": [0.7, 0.8], "exit_pct": [0.4, 0.5], "trail_atr": [5.0, 100.0]},
    }
    cfg_bt = bt_config(args, cfg)
    cfg_bt.start = None
    wf = walk_forward(frames, bench, args.strategy, grids[args.strategy], cfg_bt,
                      args.train_years, args.test_years)
    print(wf["windows"].to_string(index=False))
    print("\nOOS（未使用期間を連結した成績）:", wf["oos_metrics"])


def cmd_watch(args, cfg, provider):
    interval = args.interval or cfg.get("notify", {}).get("watch_interval_min", 30)
    args.notify = True
    while True:
        print(f"\n---- {datetime.now():%Y-%m-%d %H:%M} スクリーニング ----")
        try:
            cmd_screen(args, cfg, provider)
        except Exception as e:
            print(f"エラー: {e}")
        if args.once:
            break
        time.sleep(interval * 60)


def cmd_chart(args, cfg, provider):
    from .charts import price_chart
    df = provider.history(args.ticker, args.interval)
    bench = provider.history(args.bench, "1d")["Close"] if args.bench else None
    if args.interval == "1d":
        d = build_frame(df, bench)
    else:
        d = prepare(df, intraday=args.interval not in ("1wk",))
    sig = get_strategy(args.strategy).signals(d) if args.interval == "1d" else None
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"chart_{args.ticker}_{args.interval}.html"
    price_chart(d, f"{args.ticker} {args.interval}", sig, args.ichimoku).write_html(out)
    print(f"チャート: {out}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="swingtrader", description="テクニカル分析・スクリーニング・バックテスト")
    ap.add_argument("--config")
    ap.add_argument("--offline", action="store_true", help="合成データで動作確認（売買判断不可）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def universe(p):
        p.add_argument("--list", default="jp_core", help="config.yaml の監視リスト名")
        p.add_argument("--tickers", nargs="+", help="銘柄を直接指定（--list より優先）")
        p.add_argument("--bench", help="ベンチマーク（例: 1306.T, SPY, ^N225）")

    def btopts(p):
        p.add_argument("--start")
        p.add_argument("--end")
        p.add_argument("--max-positions", type=int)
        p.add_argument("--no-market-filter", action="store_true")

    p = sub.add_parser("analyze", help="個別銘柄のマルチタイムフレーム分析")
    p.add_argument("tickers", nargs="+")
    p.add_argument("--bench")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("screen", help="スクリーニング")
    universe(p)
    p.add_argument("--strategies", nargs="+", choices=list(STRATEGIES))
    p.add_argument("--notify", action="store_true")
    p.set_defaults(func=cmd_screen)

    p = sub.add_parser("backtest", help="バックテスト")
    universe(p); btopts(p)
    p.add_argument("--strategy", default="momentum", choices=list(STRATEGIES))
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("compare", help="全戦略のバックテスト比較")
    universe(p); btopts(p)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("walkforward", help="ウォークフォワード検証")
    universe(p); btopts(p)
    p.add_argument("--strategy", default="medium_swing", choices=list(STRATEGIES))
    p.add_argument("--train-years", type=int, default=3)
    p.add_argument("--test-years", type=int, default=1)
    p.set_defaults(func=cmd_walkforward)

    p = sub.add_parser("watch", help="定期スクリーニング＋通知")
    universe(p)
    p.add_argument("--strategies", nargs="+", choices=list(STRATEGIES))
    p.add_argument("--interval", type=int, help="分")
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("chart", help="HTML チャート出力")
    p.add_argument("ticker")
    p.add_argument("--interval", default="1d", choices=["5m", "15m", "30m", "1h", "4h", "1d", "1wk"])
    p.add_argument("--strategy", default="medium_swing", choices=list(STRATEGIES))
    p.add_argument("--bench")
    p.add_argument("--ichimoku", action="store_true")
    p.set_defaults(func=cmd_chart)

    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    provider = get_provider(args.offline)
    args.func(args, cfg, provider)


if __name__ == "__main__":
    main()
