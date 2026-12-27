#!/usr/bin/env python3
"""Download public Hyperliquid BTC candles into Freqtrade feather files.

Uses curl for transport because some sandboxed Python HTTP stacks mishandle
the egress proxy; the payload itself is Hyperliquid's public candleSnapshot.
No account, key or order is involved.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "user_data" / "data" / "hyperliquid" / "futures"
OUT.mkdir(parents=True, exist_ok=True)

# Hyperliquid returns at most about 5000 candles per request.
WINDOWS_MS = {
    "15m": 52 * 24 * 3600 * 1000,
    "1h": 208 * 24 * 3600 * 1000,
    "4h": 832 * 24 * 3600 * 1000,
}

for timeframe, window_ms in WINDOWS_MS.items():
    end = int(time.time() * 1000)
    payload = {
        "type": "candleSnapshot",
        "req": {
            "coin": "BTC",
            "interval": timeframe,
            "startTime": end - window_ms,
            "endTime": end,
        },
    }
    proc = subprocess.run(
        [
            "curl", "-sS", "--retry", "3", "--max-time", "60",
            "-H", "Content-Type: application/json",
            "--data", json.dumps(payload),
            "https://api.hyperliquid.xyz/info",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    raw = json.loads(proc.stdout)
    df = pd.DataFrame(
        {
            "date": pd.to_datetime([r["t"] for r in raw], unit="ms", utc=True),
            "open": [float(r["o"]) for r in raw],
            "high": [float(r["h"]) for r in raw],
            "low": [float(r["l"]) for r in raw],
            "close": [float(r["c"]) for r in raw],
            "volume": [float(r["v"]) for r in raw],
        }
    ).drop_duplicates("date").sort_values("date")
    path = OUT / f"BTC_USDC_USDC-{timeframe}-futures.feather"
    df.to_feather(path)
    print(timeframe, len(df), df["date"].iloc[0], "->", df["date"].iloc[-1], path)
