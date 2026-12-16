"""Scalping professionnel multi-timeframe (4h / 1h / 15m).

Stratégie « tendance + pullback » :
- 4h : biais directionnel (prix et EMA50 au-dessus/au-dessous de l'EMA200) ;
- 1h : structure alignée (EMA21 vs EMA50) et tendance réelle (ADX >= 20) ;
- 15m : déclencheur — repli vers l'EMA21 puis bougie de reprise dans le
  sens du biais, RSI7 repassant du bon côté de 50, volatilité ni morte
  ni explosive, volume présent.

Le stop est basé sur l'ATR 15m (borné), l'objectif vaut 2 fois le risque.
Fonctions pures : elles reçoivent des instantanés d'indicateurs (dicts)
et retournent un signal ou la liste des conditions bloquantes, pour que
les logs disent toujours pourquoi le bot n'a pas tradé.
"""

from __future__ import annotations

DEFAULTS = {
    "adx_min": 20.0,
    "atr_min_pct": 0.05,
    "atr_max_pct": 0.80,
    "sl_atr_mult": 1.2,
    "sl_min_pct": 0.15,
    "sl_max_pct": 0.80,
    "tp_r": 2.0,
    "pullback_atr": 0.5,
    "vol_ratio_min": 0.9,
}


def _f(d: dict, key: str, default: float = 0.0) -> float:
    try:
        return float((d or {}).get(key) or default)
    except Exception:
        return float(default)


def evaluate_pro_signal(h4: dict, h1: dict, m15: dict, cfg: dict | None = None) -> dict:
    """Évalue le signal pro. Retourne toujours un dict :

    {"side": "long"|"short"|None, "sl_pct": float, "tp_pct": float,
     "blocked_by": [raisons], "bias": "long"|"short"|None}
    """
    c = {**DEFAULTS, **(cfg or {})}
    blocked: list[str] = []

    # --- Biais 4h ---
    h4_close, h4_ema50, h4_ema200 = _f(h4, "close"), _f(h4, "ema50"), _f(h4, "ema200")
    bias = None
    if h4_close > 0 and h4_ema200 > 0:
        if h4_close > h4_ema200 and h4_ema50 > h4_ema200:
            bias = "long"
        elif h4_close < h4_ema200 and h4_ema50 < h4_ema200:
            bias = "short"
    if bias is None:
        blocked.append("biais 4h neutre (prix/EMA50 vs EMA200)")
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked, "bias": None}

    # --- Structure 1h ---
    h1_ema21, h1_ema50, h1_adx = _f(h1, "ema21"), _f(h1, "ema50"), _f(h1, "adx")
    if bias == "long" and not h1_ema21 > h1_ema50:
        blocked.append("structure 1h non haussière (EMA21 <= EMA50)")
    if bias == "short" and not h1_ema21 < h1_ema50:
        blocked.append("structure 1h non baissière (EMA21 >= EMA50)")
    if h1_adx < float(c["adx_min"]):
        blocked.append(f"ADX 1h faible ({h1_adx:.1f} < {float(c['adx_min']):.0f})")

    # --- Déclencheur 15m ---
    close, open_, high, low = _f(m15, "close"), _f(m15, "open"), _f(m15, "high"), _f(m15, "low")
    ema21, atr = _f(m15, "ema21"), _f(m15, "atr")
    atr_pct = _f(m15, "atr_pct")
    rsi, rsi_prev = _f(m15, "rsi7"), _f(m15, "rsi7_prev")
    vol_ratio = _f(m15, "vol_ratio", 1.0)

    if close <= 0 or ema21 <= 0 or atr <= 0:
        blocked.append("données 15m insuffisantes")
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked, "bias": bias}

    if not (float(c["atr_min_pct"]) <= atr_pct <= float(c["atr_max_pct"])):
        blocked.append(f"volatilité 15m hors plage (ATR {atr_pct:.2f} %)")
    if vol_ratio < float(c["vol_ratio_min"]):
        blocked.append(f"volume 15m faible (ratio {vol_ratio:.2f})")

    pull_zone = float(c["pullback_atr"]) * atr
    if bias == "long":
        if low > ema21 + pull_zone:
            blocked.append("pas de repli vers l'EMA21 15m")
        if not (close > ema21 and close > open_):
            blocked.append("pas de bougie de reprise haussière 15m")
        if not (rsi > 50.0 and rsi > rsi_prev):
            blocked.append(f"RSI7 15m non haussier ({rsi:.1f})")
    else:
        if high < ema21 - pull_zone:
            blocked.append("pas de repli vers l'EMA21 15m")
        if not (close < ema21 and close < open_):
            blocked.append("pas de bougie de reprise baissière 15m")
        if not (rsi < 50.0 and rsi < rsi_prev):
            blocked.append(f"RSI7 15m non baissier ({rsi:.1f})")

    if blocked:
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked, "bias": bias}

    sl_pct = min(
        max(float(c["sl_atr_mult"]) * atr_pct, float(c["sl_min_pct"])),
        float(c["sl_max_pct"]),
    )
    tp_pct = float(c["tp_r"]) * sl_pct
    return {
        "side": bias,
        "sl_pct": round(sl_pct, 4),
        "tp_pct": round(tp_pct, 4),
        "blocked_by": [],
        "bias": bias,
    }
