"""Journal forward paper: vrais trades en avant, jamais de replay.

A chaque run, seules les bougies 15m cloturees APRES le dernier traitement
sont evaluees, une seule fois. Le premier run initialise le compteur a zero
sans rattraper le passe. Memes regles que BtcKiloShadowStrategy : tendance
4h/1h, trigger pullback 15m, RSI, volume, volatilite, stop 1,2% prix (1R),
breakeven +0,5R, trailing des +0,75R distance 0,35R, cible 2,5R, sortie
structure, frais 0,045% par cote, risque 0,5% du portefeuille paper par trade.
Kilo est seulement rattache a l'ouverture (avis du run), jamais bloquant.
Aucun ordre reel, aucune cle Hyperliquid.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "user_data" / "data" / "hyperliquid" / "futures"
STATE = Path(os.environ.get("FORWARD_STATE", ROOT / "state" / "forward.json"))
FEE = 0.00045
R_PCT = 0.012  # 1R = 1,2% de prix (stop dur -2,4% marge, levier 2)


def ema(s, span):
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


def rsi(close, period=14):
    d = close.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return 100 - (100 / (1 + gain / loss.replace(0, np.nan)))


def atr(df, period=14):
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def load(tf):
    df = pd.read_feather(DATA / f"BTC_USDC_USDC-{tf}-futures.feather")
    df["date"] = pd.to_datetime(df["date"], utc=True)
    return df.sort_values("date").reset_index(drop=True)


def indicators(df):
    df = df.copy()
    df["ema20"], df["ema50"] = ema(df["close"], 20), ema(df["close"], 50)
    df["rsi"], df["atr"] = rsi(df["close"]), atr(df)
    df["atr_pct"] = df["atr"] / df["close"]
    df["volume_ma"] = df["volume"].rolling(20).mean()
    return df


def signal_at(row, prev, h1, h4):
    """Retourne 'long', 'short' ou None, memes conditions que la strategie."""
    if pd.isna(row["ema50"]) or pd.isna(h1["ema50"]) or pd.isna(h4["ema50"]):
        return None
    if not (0.0005 <= row["atr_pct"] <= 0.01):
        return None
    if not row["volume"] > 0.7 * row["volume_ma"]:
        return None
    long_trend = h4["ema20"] > h4["ema50"] and h1["close"] > h1["ema20"] > h1["ema50"]
    short_trend = h4["ema20"] < h4["ema50"] and h1["close"] < h1["ema20"] < h1["ema50"]
    long_trig = prev["close"] <= prev["ema20"] and row["close"] > row["ema20"] and row["close"] > row["open"]
    short_trig = prev["close"] >= prev["ema20"] and row["close"] < row["ema20"] and row["close"] < row["open"]
    if long_trend and long_trig and 45 <= row["rsi"] <= 68:
        return "long"
    if short_trend and short_trig and 32 <= row["rsi"] <= 55:
        return "short"
    return None


def kilo_avis():
    path = os.environ.get("KILO_AVIS_FILE", "")
    if not path or not Path(path).exists():
        return None
    try:
        data = json.loads(Path(path).read_text().strip().splitlines()[-1])
        content = data.get("kilo", {}).get("choices", [{}])[0].get("message", {}).get("content", "")
        return json.loads(content) if content else None
    except Exception:
        return None


def close_trade(state, trade, price, when, reason):
    sign = 1 if trade["side"] == "long" else -1
    gross_pct = sign * (price / trade["entry"] - 1)
    net_pct = gross_pct - 2 * FEE
    pnl = trade["notional"] * net_pct
    state["wallet"] += pnl
    state["closed"].append({**trade, "exit": price, "exit_time": when, "reason": reason,
                             "pnl_usdc": round(pnl, 4), "r_multiple": round(net_pct / R_PCT, 3)})
    state["open"] = None


def main():
    m15, h1, h4 = indicators(load("15m")), indicators(load("1h")), indicators(load("4h"))
    m15 = m15.iloc[:-1]  # derniere bougie possiblement incomplete
    last = m15.iloc[-1]
    if STATE.exists():
        state = json.loads(STATE.read_text())
    else:
        state = {"wallet": 1000.0, "open": None, "closed": [],
                 "last_processed": last["date"].isoformat(), "started": last["date"].isoformat()}
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1))
        print(json.dumps({"forward_init": True, "closed_forward": 0, "target": 100,
                          "wallet": state["wallet"], "started": state["started"]}))
        return
    new = m15[m15["date"] > pd.Timestamp(state["last_processed"])]
    for _, row in new.iterrows():
        idx = row.name
        prev = m15.loc[idx - 1]
        h1r = h1[h1["date"] <= row["date"]].iloc[-1]
        h4r = h4[h4["date"] <= row["date"]].iloc[-1]
        trade = state["open"]
        if trade:
            sign = 1 if trade["side"] == "long" else -1
            peak = max(trade["peak"], row["high"]) if sign > 0 else min(trade["peak"], row["low"])
            trade["peak"] = float(peak)
            profit_r = sign * (peak / trade["entry"] - 1) / R_PCT
            stop = trade["entry"] * (1 - sign * R_PCT)
            if profit_r >= 0.75:
                stop = peak * (1 - sign * R_PCT * 0.35)
            elif profit_r >= 0.5:
                stop = trade["entry"] * (1 + sign * R_PCT * 0.05)
            target = trade["entry"] * (1 + sign * R_PCT * 2.5)
            hit_stop = row["low"] <= stop if sign > 0 else row["high"] >= stop
            hit_target = row["high"] >= target if sign > 0 else row["low"] <= target
            when = row["date"].isoformat()
            if hit_stop:  # conservateur : stop avant cible si les deux sont touches
                close_trade(state, trade, float(stop), when, "stop_trailing")
            elif hit_target:
                close_trade(state, trade, float(target), when, "target_2_5R")
            elif (sign > 0 and h4r["ema20"] < h4r["ema50"] and row["close"] < row["ema50"]) or \
                 (sign < 0 and h4r["ema20"] > h4r["ema50"] and row["close"] > row["ema50"]):
                close_trade(state, trade, float(row["close"]), when, "structure_broken")
        if state["open"] is None:
            side = signal_at(row, prev, h1r, h4r)
            if side:
                notional = state["wallet"] * 0.005 / R_PCT
                state["open"] = {"side": side, "entry": float(row["close"]),
                                 "entry_time": row["date"].isoformat(),
                                 "notional": round(notional, 2), "peak": float(row["close"]),
                                 "kilo_avis": kilo_avis()}
        state["last_processed"] = row["date"].isoformat()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1))
    closed = state["closed"]
    print(json.dumps({"closed_forward": len(closed), "target": 100,
                      "wallet": round(state["wallet"], 2),
                      "net_usdc": round(state["wallet"] - 1000, 2),
                      "open": state["open"], "last_processed": state["last_processed"]}))


if __name__ == "__main__":
    main()
