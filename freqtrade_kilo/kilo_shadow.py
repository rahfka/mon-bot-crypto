#!/usr/bin/env python3
"""Ask Kilo for a shadow opinion from public BTC features.

No order is placed. Without KILO_API_KEY it tries Kilo's free anonymous route
and records the exact HTTP result instead of pretending it worked.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "user_data" / "data" / "hyperliquid" / "futures"
STATE = ROOT / "state"
STATE.mkdir(parents=True, exist_ok=True)


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


def features(tf: str) -> dict:
    df = pd.read_feather(DATA / f"BTC_USDC_USDC-{tf}-futures.feather")
    close = df["close"]
    ema20, ema50 = ema(close, 20), ema(close, 50)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, pd.NA))
    return {
        "timeframe": tf,
        "last_candle_utc": str(df["date"].iloc[-1]),
        "close": float(close.iloc[-1]),
        "ema20": float(ema20.iloc[-1]),
        "ema50": float(ema50.iloc[-1]),
        "trend": "haussier" if ema20.iloc[-1] > ema50.iloc[-1] else "baissier",
        "rsi14": float(rsi.iloc[-1]),
        "volume_last": float(df["volume"].iloc[-1]),
        "volume_ma20": float(df["volume"].tail(20).mean()),
    }


payload_features = [features(tf) for tf in ("15m", "1h", "4h")]
model = os.environ.get("KILO_MODEL", "kilo-auto/free")
api_key = os.environ.get("KILO_API_KEY", "").strip()
body = {
    "model": model,
    "messages": [
        {"role": "system", "content": "Analyste crypto prudent. Réponds uniquement en JSON valide, sans promesse de profit."},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "features": payload_features,
                    "question": "Second avis shadow seulement. Format: {\"avis\":\"long|short|attendre\",\"confiance\":0-100,\"raison\":\"max 25 mots\",\"invalidation\":\"condition courte\"}",
                },
                ensure_ascii=False,
            ),
        },
    ],
    "temperature": 0,
    "max_tokens": 1200,
}
cmd = [
    "curl", "-sS", "--max-time", "60", "-w", "\n%{http_code}",
    "-H", "Content-Type: application/json",
]
if api_key:
    cmd += ["-H", f"Authorization: Bearer {api_key}"]
cmd += ["--data", json.dumps(body), "https://ai-gateway.kilo.ai/api/v1/chat/completions"]
proc = subprocess.run(cmd, capture_output=True, text=True)
raw, _, status = proc.stdout.rpartition("\n")
record = {
    "ts": datetime.now(timezone.utc).isoformat(),
    "event": "kilo_hourly_shadow",
    "model": model,
    "authenticated": bool(api_key),
    "http_status": int(status) if status.isdigit() else None,
    "features": payload_features,
    "response": raw[:4000],
    "curl_stderr": proc.stderr[:500],
}
with (STATE / "kilo-shadow.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
print(json.dumps(record, ensure_ascii=False, indent=2))
