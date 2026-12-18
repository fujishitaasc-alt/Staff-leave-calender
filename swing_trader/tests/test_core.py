import numpy as np
import pandas as pd
import pytest

from swingtrader import indicators as ind
from swingtrader.backtest import BTConfig, prepare_frames, run_backtest
from swingtrader.data import SyntheticProvider
from swingtrader.strategies import STRATEGIES, build_frame, get_strategy


@pytest.fixture(scope="module")
def daily():
    return SyntheticProvider().history("TEST", "1d")


def test_sma_ema_basic():
    s = pd.Series([1, 2, 3, 4, 5], dtype=float)
    assert ind.sma(s, 3).iloc[-1] == 4
    e = ind.ema(s, 2)
    assert e.iloc[-1] == pytest.approx(4.50617, abs=1e-4)


def test_rsi_bounds_and_monotonic():
    up = pd.Series(np.arange(1, 60, dtype=float))
    assert ind.rsi(up).iloc[-1] == pytest.approx(100)
    dn = up[::-1].reset_index(drop=True)
    assert ind.rsi(dn).iloc[-1] == pytest.approx(0)


def test_atr_constant_range():
    n = 50
    df = pd.DataFrame({"Open": 10.0, "High": 11.0, "Low": 9.0, "Close": 10.0, "Volume": 1}, index=range(n))
    assert ind.atr(df, 14).iloc[-1] == pytest.approx(2.0)


def test_add_all_no_lookahead(daily):
    """t 時点までのデータで計算した値と、全期間で計算した t 時点の値が一致すること。"""
    full = build_frame(daily)
    cut = 1500
    part = build_frame(daily.iloc[: cut + 1])
    t = daily.index[cut]
    cols = [c for c in full.columns if full[c].dtype != object]
    a, b = full.loc[t, cols].astype(float), part.loc[t, cols].astype(float)
    diff = (a - b).abs() / (a.abs() + 1e-9)
    bad = diff[(diff > 1e-6) & ~(a.isna() & b.isna())]
    assert bad.empty, f"先読みの疑い: {list(bad.index)}"


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_signals_no_lookahead(daily, name):
    st = get_strategy(name)
    full = st.signals(build_frame(daily))
    cut = 1800
    part = st.signals(build_frame(daily.iloc[: cut + 1]))
    t = daily.index[cut]
    for col in ("entry", "setup", "exit"):
        assert bool(full.at[t, col]) == bool(part.at[t, col])


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_backtest_accounting(name):
    prov = SyntheticProvider()
    data = prov.history_many(["A", "B", "C", "D"], "1d")
    bench = prov.history("IDX", "1d")
    frames = prepare_frames(data, bench)
    cfg = BTConfig(initial_capital=1_000_000, commission=0.001, slippage=0.0)
    res = run_backtest(frames, get_strategy(name), cfg, bench)
    assert res.metrics["trades"] > 0
    # 全決済済みの取引の損益合計 + 含み損益 = 資産増減
    closed_pnl = res.trades["pnl"].sum()
    open_pnl = res.open_positions["unrealized"].sum() if not res.open_positions.empty else 0.0
    assert res.equity.iloc[-1] - cfg.initial_capital == pytest.approx(closed_pnl + open_pnl, abs=0.006 * len(res.trades) + 1e-6)  # pnl は小数2桁丸め
    assert (res.trades["exit_date"] >= res.trades["entry_date"]).all()
    assert res.equity.min() > 0
    # エントリー日はシグナル日の翌営業日以降
    sig = get_strategy(name).signals(frames["A"])
    tA = res.trades[res.trades["ticker"] == "A"]
    for d in tA["entry_date"]:
        prev = frames["A"].index[frames["A"].index.get_loc(d) - 1]
        assert bool(sig.at[prev, "entry"])


def test_repair_splits():
    from swingtrader.data import repair_splits
    idx = pd.date_range("2024-01-01", periods=8, freq="B")
    c = np.array([100, 101, 10.2, 10.3, 104, 105, 10.6, 10.7])  # 一時的な誤り → 恒久的な分割漏れ
    df = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1000.0}, index=idx)
    out = repair_splits(df)
    assert out["Close"].pct_change().abs().max() < 0.05
    assert out["Close"].iloc[-1] == pytest.approx(10.7)


def test_warns_when_benchmark_starts_late():
    prov = SyntheticProvider()
    frames = prepare_frames(prov.history_many(["A", "B"], "1d"), None)
    bench = prov.history("IDX", "1d").iloc[1500:]  # 途中から始まる指数
    res = run_backtest(frames, get_strategy("position"), BTConfig(), bench)
    assert "warnings" in res.metrics
