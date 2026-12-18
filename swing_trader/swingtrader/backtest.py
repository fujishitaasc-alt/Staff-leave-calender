"""ポートフォリオ型バックテスト（日足）。

前提（先読みを排除するためのルール）:
- シグナルは当日終値で確定 → 翌営業日の始値で約定（スリッページ・手数料込み）
- ストップは日中の安値で判定。窓を開けてストップを下回った場合は始値で約定（不利側）
- ストップと利確が同じ日に触れた場合はストップを優先（保守的）
- ポジションサイズ = 資産 × 1トレードのリスク率 ÷ (エントリー − ストップ)、上限あり
- ベンチマーク（インデックス）のバイ＆ホールドと同条件で比較
"""
from __future__ import annotations

import itertools
import math
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import indicators as ind
from .strategies import Strategy, build_frame, get_strategy


@dataclass
class BTConfig:
    initial_capital: float = 1_000_000
    risk_per_trade: float = 0.01      # 1トレードで資産の何%を失うリスクを取るか
    max_positions: int = 5
    max_weight: float = 0.25          # 1銘柄の最大比率
    commission: float = 0.0005        # 片道手数料率
    slippage: float = 0.0005          # 片道スリッページ率
    lot_size: int = 1                 # 売買単位（日本株の単元なら 100）
    market_filter: bool = True        # ベンチマークが200日線の下なら新規エントリー停止
    start: str | None = None
    end: str | None = None


@dataclass
class Position:
    ticker: str
    shares: int
    entry_date: pd.Timestamp
    entry_price: float
    stop: float
    init_stop: float
    target: float
    risk_ps: float
    highest_close: float
    bars: int = 0


@dataclass
class BTResult:
    equity: pd.Series
    benchmark: pd.Series | None
    trades: pd.DataFrame
    metrics: dict
    bench_metrics: dict
    config: dict
    strategy: str
    params: dict = field(default_factory=dict)
    open_positions: pd.DataFrame = field(default_factory=pd.DataFrame)

    def yearly(self) -> pd.DataFrame:
        s = self.equity.resample("YE").last()
        s = pd.concat([pd.Series([self.equity.iloc[0]], index=[self.equity.index[0]]), s])
        out = pd.DataFrame({"strategy_%": s.pct_change().dropna() * 100})
        if self.benchmark is not None:
            b = self.benchmark.resample("YE").last()
            b = pd.concat([pd.Series([self.benchmark.iloc[0]], index=[self.benchmark.index[0]]), b])
            out["benchmark_%"] = b.pct_change().dropna() * 100
            out["excess_%"] = out["strategy_%"] - out["benchmark_%"]
        out.index = out.index.year
        return out.round(2)


# ------------------------------------------------------------------ 指標計算


def perf_metrics(equity: pd.Series, periods: int = 252) -> dict:
    equity = equity.dropna()
    if len(equity) < 2:
        return {}
    r = equity.pct_change().dropna()
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    total = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else np.nan
    vol = r.std() * math.sqrt(periods)
    sharpe = r.mean() / r.std() * math.sqrt(periods) if r.std() > 0 else np.nan
    down = r[r < 0].std()
    sortino = r.mean() / down * math.sqrt(periods) if down and down > 0 else np.nan
    dd = equity / equity.cummax() - 1
    mdd = dd.min()
    out = {
        "total_return_%": round(total * 100, 2),
        "cagr_%": round(cagr * 100, 2),
        "volatility_%": round(vol * 100, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "max_drawdown_%": round(mdd * 100, 2),
        "calmar": round(cagr / abs(mdd), 2) if mdd < 0 else np.nan,
    }
    return {k: float(v) for k, v in out.items()}


def trade_metrics(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"trades": 0}
    wins, losses = trades[trades["pnl"] > 0], trades[trades["pnl"] <= 0]
    gp, gl = wins["pnl"].sum(), -losses["pnl"].sum()
    return {
        "trades": int(len(trades)),
        "win_rate_%": round(len(wins) / len(trades) * 100, 1),
        "avg_win_%": round(wins["ret_%"].mean(), 2) if len(wins) else 0,
        "avg_loss_%": round(losses["ret_%"].mean(), 2) if len(losses) else 0,
        "profit_factor": round(gp / gl, 2) if gl > 0 else np.inf,
        "expectancy_R": round(trades["R"].mean(), 2),
        "avg_hold_days": round(trades["bars"].mean(), 1),
        "best_trade_%": round(trades["ret_%"].max(), 2),
        "worst_trade_%": round(trades["ret_%"].min(), 2),
    }


# ------------------------------------------------------------------ 本体


def prepare_frames(data: dict[str, pd.DataFrame], bench: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    bc = bench["Close"] if bench is not None and not bench.empty else None
    frames = {t: build_frame(df, bc) for t, df in data.items() if len(df) >= 260}
    return add_cross_section(frames)


def add_cross_section(frames: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """銘柄間の相対順位（モメンタムのパーセンタイル）を各フレームに付与。
    各日付で、その日にデータがある銘柄の中での順位（0〜1）。先読みなし。"""
    if not frames:
        return frames
    mom = pd.DataFrame({t: f["mom"] for t, f in frames.items()})
    pct = mom.rank(axis=1, pct=True)
    cnt = mom.notna().sum(axis=1)
    pct = pct.where(cnt >= 5)  # 比較対象が少なすぎる日は無効
    for t, f in frames.items():
        f["mom_pct"] = pct[t].reindex(f.index)
    return frames


def run_backtest(frames: dict[str, pd.DataFrame], strategy: Strategy, cfg: BTConfig,
                 bench: pd.DataFrame | None = None) -> BTResult:
    sigs = {t: strategy.signals(f) for t, f in frames.items()}
    dates = sorted(set().union(*[f.index for f in frames.values()])) if frames else []
    dates = pd.DatetimeIndex(dates)
    if cfg.start:
        dates = dates[dates >= pd.Timestamp(cfg.start, tz=dates.tz)]
    if cfg.end:
        dates = dates[dates < pd.Timestamp(cfg.end, tz=dates.tz)]
    # 指標が揃うまで（200日）を除外
    warm = [f.index[min(len(f) - 1, 210)] for f in frames.values()]
    if warm:
        dates = dates[dates >= min(warm)]
    if len(dates) == 0:
        raise ValueError("バックテスト期間にデータがありません")

    market_ok = pd.Series(True, index=dates)
    warnings: list[str] = []
    if bench is not None and not bench.empty and bench.index[0] + pd.Timedelta(days=300) > dates[0]:
        warnings.append(f"ベンチマークのデータが {bench.index[0]:%Y-%m-%d} 開始のため、それ以前は"
                        "マーケットフィルターが効かず、指数との比較も期間がずれます（日本株の長期検証は ^N225 を使用）")
    if cfg.market_filter and bench is not None and not bench.empty:
        bclose = bench["Close"]
        ok = (bclose > ind.sma(bclose, 200)) | ind.sma(bclose, 200).isna()
        market_ok = ok.reindex(dates.union(ok.index)).ffill().reindex(dates).fillna(True).astype(bool)

    bars = {t: f[["Open", "High", "Low", "Close", "atr"]] for t, f in frames.items()}
    last_close: dict[str, float] = {}
    cash = cfg.initial_capital
    positions: dict[str, Position] = {}
    pending_entries: list[tuple[str, pd.Series]] = []
    pending_exits: dict[str, str] = {}
    trades: list[dict] = []
    equity_curve = []
    fee = cfg.commission + cfg.slippage

    def equity_now() -> float:
        return cash + sum(p.shares * last_close.get(t, p.entry_price) for t, p in positions.items())

    def close_pos(t: str, price: float, date, reason: str):
        nonlocal cash
        p = positions.pop(t)
        fill = price * (1 - fee)
        cash += p.shares * fill
        pnl = p.shares * (fill - p.entry_price)
        trades.append({
            "ticker": t, "entry_date": p.entry_date, "exit_date": date,
            "entry": round(p.entry_price, 4), "exit": round(fill, 4), "shares": p.shares,
            "pnl": round(pnl, 2), "ret_%": round((fill / p.entry_price - 1) * 100, 2),
            "R": round((fill - p.entry_price) / p.risk_ps, 2) if p.risk_ps > 0 else 0.0,
            "bars": p.bars, "reason": reason,
        })

    prev_equity = cfg.initial_capital
    for date in dates:
        # 1) 始値: 決済予約 → 新規予約
        for t, reason in list(pending_exits.items()):
            if t in positions and date in bars[t].index:
                close_pos(t, float(bars[t].at[date, "Open"]), date, reason)
                pending_exits.pop(t)
        for t, sig in pending_entries:
            if t in positions or date not in bars[t].index or len(positions) >= cfg.max_positions:
                continue
            o = float(bars[t].at[date, "Open"])
            stop = float(sig["stop"])
            if not np.isfinite(stop) or o <= stop:
                continue  # 窓を開けてストップを割った → 見送り
            fill = o * (1 + fee)
            risk_ps = fill - stop
            shares = prev_equity * cfg.risk_per_trade / risk_ps
            shares = min(shares, prev_equity * cfg.max_weight / fill, cash / fill)
            shares = int(shares // cfg.lot_size * cfg.lot_size)
            if shares <= 0:
                continue
            cash -= shares * fill
            tgt = float(sig["target"]) if np.isfinite(sig["target"]) else np.nan
            if np.isfinite(tgt) and strategy.target_r:  # 約定価格基準で目標を再計算
                tgt = fill + strategy.target_r * risk_ps
            positions[t] = Position(t, shares, date, fill, stop, stop, tgt, risk_ps, o)
        pending_entries = []

        # 2) 日中: ストップ・利確
        for t in list(positions):
            if date not in bars[t].index:
                continue
            b = bars[t].loc[date]
            p = positions[t]
            if b["Low"] <= p.stop:
                close_pos(t, min(float(b["Open"]), p.stop), date, "stop")
            elif np.isfinite(p.target) and b["High"] >= p.target:
                close_pos(t, max(float(b["Open"]), p.target), date, "target")

        # 3) 終値: 評価・トレーリング・決済シグナル
        for t in bars:
            if date in bars[t].index:
                last_close[t] = float(bars[t].at[date, "Close"])
        for t, p in positions.items():
            if date not in bars[t].index:
                continue
            b = bars[t].loc[date]
            p.bars += 1
            p.highest_close = max(p.highest_close, float(b["Close"]))
            if strategy.trail_atr and np.isfinite(b["atr"]):
                p.stop = max(p.stop, p.highest_close - strategy.trail_atr * float(b["atr"]))
            if strategy.breakeven_r and b["Close"] - p.entry_price >= strategy.breakeven_r * p.risk_ps:
                p.stop = max(p.stop, p.entry_price)
            s = sigs[t]
            if date in s.index and bool(s.at[date, "exit"]):
                pending_exits[t] = "signal"
            elif strategy.max_hold and p.bars >= strategy.max_hold:
                pending_exits[t] = "time"

        eq = equity_now()
        equity_curve.append((date, eq))
        prev_equity = eq

        # 4) 新規エントリー候補（翌日始値で執行）
        if not market_ok.get(date, True):
            continue
        slots = cfg.max_positions - (len(positions) - len(pending_exits))
        if slots <= 0:
            continue
        cands = []
        for t, s in sigs.items():
            if t in positions or date not in s.index:
                continue
            row = s.loc[date]
            if bool(row["entry"]):
                cands.append((float(row["rank"]), t, row))
        cands.sort(key=lambda x: -x[0])
        pending_entries = [(t, row) for _, t, row in cands[:slots]]

    equity = pd.Series(dict(equity_curve)).sort_index()
    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        for col in ("entry_date", "exit_date"):
            trades_df[col] = pd.to_datetime(trades_df[col])
    bseries = None
    bench_m: dict = {}
    if bench is not None and not bench.empty:
        bc = bench["Close"].reindex(equity.index.union(bench.index)).ffill().reindex(equity.index).dropna()
        if not bc.empty:
            bseries = bc / bc.iloc[0] * cfg.initial_capital
            bench_m = perf_metrics(bseries)
    metrics = perf_metrics(equity)
    metrics.update(trade_metrics(trades_df))
    if warnings:
        metrics["warnings"] = " / ".join(warnings)
    metrics["exposure_%"] = round(_exposure(trades_df, equity.index) * 100, 1)
    if bseries is not None:
        metrics.update(_alpha_beta(equity, bseries))
        metrics["excess_cagr_%"] = round(metrics.get("cagr_%", 0) - bench_m.get("cagr_%", 0), 2)
    open_df = pd.DataFrame([{
        "ticker": t, "entry_date": p.entry_date, "entry": p.entry_price, "shares": p.shares, "stop": p.stop,
        "last": last_close.get(t, p.entry_price),
        "unrealized": p.shares * (last_close.get(t, p.entry_price) - p.entry_price),
    } for t, p in positions.items()])
    return BTResult(equity, bseries, trades_df, metrics, bench_m, asdict(cfg), strategy.name, strategy.params,
                    open_df)


def _exposure(trades: pd.DataFrame, idx: pd.DatetimeIndex) -> float:
    if trades.empty:
        return 0.0
    held = pd.Series(False, index=idx)
    for _, tr in trades.iterrows():
        held |= (idx >= tr["entry_date"]) & (idx <= tr["exit_date"])
    return float(held.mean())


def _alpha_beta(eq: pd.Series, bench: pd.Series) -> dict:
    r = pd.concat([eq.pct_change(), bench.pct_change()], axis=1).dropna()
    if len(r) < 30 or r.iloc[:, 1].var() == 0:
        return {}
    beta = r.cov().iloc[0, 1] / r.iloc[:, 1].var()
    alpha = (r.iloc[:, 0].mean() - beta * r.iloc[:, 1].mean()) * 252
    return {"beta": round(beta, 2), "alpha_ann_%": round(alpha * 100, 2)}


# ------------------------------------------------------------------ 比較・検証


def compare_strategies(frames, bench, cfg: BTConfig, names=None) -> pd.DataFrame:
    names = names or ["short_swing", "medium_swing", "position"]
    rows = {}
    for n in names:
        res = run_backtest(frames, get_strategy(n), cfg, bench)
        rows[n] = res.metrics
    out = pd.DataFrame(rows).T
    if bench is not None:
        b = run_backtest(frames, get_strategy(names[0]), cfg, bench).bench_metrics
        out.loc["benchmark(B&H)"] = pd.Series(b)
    return out


def walk_forward(frames, bench, strategy_name: str, grid: dict[str, list], cfg: BTConfig,
                 train_years: int = 3, test_years: int = 1, objective: str = "sharpe") -> dict:
    """ウォークフォワード検証: 学習期間でパラメータを選び、直後の未使用期間で評価。
    過剰最適化の検出が目的。OOS（アウトオブサンプル）の成績を重視すること。"""
    all_dates = pd.DatetimeIndex(sorted(set().union(*[f.index for f in frames.values()])))
    start = all_dates[0] + pd.DateOffset(days=300)  # ウォームアップ
    end = all_dates[-1]
    keys = list(grid)
    combos = [dict(zip(keys, v)) for v in itertools.product(*grid.values())] or [{}]
    windows = []
    t0 = start
    while t0 + pd.DateOffset(years=train_years + test_years) <= end + pd.DateOffset(days=1):
        tr_end = t0 + pd.DateOffset(years=train_years)
        te_end = tr_end + pd.DateOffset(years=test_years)
        windows.append((t0, tr_end, te_end))
        t0 = t0 + pd.DateOffset(years=test_years)
    fmt = lambda x: x.tz_localize(None).strftime("%Y-%m-%d") if x.tzinfo else x.strftime("%Y-%m-%d")  # noqa
    rows, oos_curves = [], []
    for a, b, c in windows:
        best, best_val = None, -np.inf
        for params in combos:
            cfg_tr = BTConfig(**{**asdict(cfg), "start": fmt(a), "end": fmt(b)})
            try:
                m = run_backtest(frames, get_strategy(strategy_name, **params), cfg_tr, bench).metrics
            except ValueError:
                continue
            val = m.get(objective, -np.inf)
            val = -np.inf if val is None or (isinstance(val, float) and np.isnan(val)) else val
            if val > best_val:
                best, best_val = params, val
        if best is None:
            continue
        cfg_te = BTConfig(**{**asdict(cfg), "start": fmt(b), "end": fmt(c)})
        res = run_backtest(frames, get_strategy(strategy_name, **best), cfg_te, bench)
        rows.append({"train": f"{fmt(a)}〜{fmt(b)}", "test": f"{fmt(b)}〜{fmt(c)}", "params": best,
                     f"train_{objective}": best_val, **{f"oos_{k}": v for k, v in res.metrics.items()
                                                       if k in ("cagr_%", "sharpe", "max_drawdown_%", "trades",
                                                                "excess_cagr_%")}})
        oos_curves.append(res.equity.pct_change().fillna(0))
    oos = None
    if oos_curves:
        oos = (1 + pd.concat(oos_curves)).cumprod() * cfg.initial_capital
        oos = oos[~oos.index.duplicated()]
    return {"windows": pd.DataFrame(rows), "oos_equity": oos,
            "oos_metrics": perf_metrics(oos) if oos is not None else {}}
