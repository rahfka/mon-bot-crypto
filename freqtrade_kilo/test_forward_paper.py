import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "forward_paper", Path(__file__).parent / "forward_paper.py")
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)


def test_close_trade_fees_and_r():
    state = {"wallet": 1000.0, "open": {"side": "long", "entry": 100.0, "notional": 416.67, "peak": 103.0},
             "closed": []}
    fp.close_trade(state, state["open"], 103.0, "2026-12-27T00:00:00+00:00", "target_2_5R")
    assert state["open"] is None
    assert len(state["closed"]) == 1
    # +3% brut - 0,09% frais = +2,91% sur 416,67 = +12,125
    assert abs(state["closed"][0]["pnl_usdc"] - 12.125) < 0.01
    assert state["wallet"] > 1000


def test_signal_none_when_flat():
    import pandas as pd
    row = pd.Series({"ema20": 100, "ema50": 100, "rsi": 50, "atr_pct": 0.002,
                     "volume": 10, "volume_ma": 10, "close": 100, "open": 100})
    h = pd.Series({"ema20": 100, "ema50": 100, "close": 100})
    assert fp.signal_at(row, row, h, h) is None
