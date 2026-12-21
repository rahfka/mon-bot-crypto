"""Variante momentum en ombre (shadow) — journalisée, jamais tradée.

Règles pré-enregistrées le 2026-12-21 (décision utilisateur) :
- Entrée : biais 1D (même calcul que la v2), cassure du canal Donchian
  20 bougies 15m dans le sens du biais (clôture au-delà de l'extrême des
  20 bougies précédentes), prix au-delà de l'EMA21 15m dans le sens du
  biais, volume 15m >= 1,5x la moyenne 20, ADX 4H >= 15.
- Stop : extrême opposé du canal (swing), borné entre 0,5 et 3 ATR.
- Gestion identique à la v2 : breakeven à +1R, trailing 0,5R dès +1,5R,
  take-profit 4R, sortie au plus tard après 48 h.
- Une position ombre max par symbole ; ré-entrée seulement sur une
  nouvelle cassure (le prix doit repasser dans le canal entre-temps).
- Critère d'activation (pré-enregistré) : >= 30 trades ombre clos ET
  espérance ombre > 0 ET supérieure à l'espérance v2 mesurée sur la
  même fenêtre. Tant que le critère n'est pas atteint, aucun ordre réel.

Aucune fonction de ce module ne touche à l'exchange : entrée/sortie
sont simulées sur les bougies 15m clôturées (stop prioritaire si le
stop et le TP sont touchés dans la même bougie — hypothèse prudente).
"""

from __future__ import annotations

SHADOW_ADX_MIN = 15.0
SHADOW_VOL_MIN = 1.5
SHADOW_TP_R = 4.0
SHADOW_BE_R = 1.0
SHADOW_TRAIL_FROM_R = 1.5
SHADOW_TRAIL_R = 0.5
SHADOW_MAX_HOURS = 48.0
SHADOW_MIN_STOP_ATR = 0.5
SHADOW_MAX_STOP_ATR = 3.0


def _f(d: dict, key: str, default: float = 0.0) -> float:
    try:
        return float(d.get(key, default) or default)
    except (TypeError, ValueError):
        return default


def shadow_bias(d1: dict) -> str | None:
    close, ema50, ema200 = _f(d1, "close"), _f(d1, "ema50"), _f(d1, "ema200")
    if close > 0 and ema200 > 0:
        if close > ema200 and ema50 > ema200:
            return "long"
        if close < ema200 and ema50 < ema200:
            return "short"
    return None


def evaluate_shadow_signal(d1: dict, h4: dict, m15: dict) -> dict:
    """Signal momentum ombre. Retourne {side, entry, sl, tp, blocked_by}."""
    blocked: list[str] = []
    bias = shadow_bias(d1)
    if bias is None:
        return {"side": None, "blocked_by": ["biais 1D neutre"], "bias": None}

    close = _f(m15, "close")
    ema21 = _f(m15, "ema21")
    atr = _f(m15, "atr")
    don_high = _f(m15, "donchian_high_20")
    don_low = _f(m15, "donchian_low_20")
    vol_ratio = _f(m15, "vol_ratio", 1.0)
    adx = _f(h4, "adx")

    if close <= 0 or atr <= 0 or don_high <= 0 or don_low <= 0:
        return {"side": None, "blocked_by": ["données 15m insuffisantes"], "bias": bias}

    if adx < SHADOW_ADX_MIN:
        blocked.append(f"ADX 4H faible ({adx:.1f} < {SHADOW_ADX_MIN:.0f})")
    if vol_ratio < SHADOW_VOL_MIN:
        blocked.append(f"volume 15m faible (ratio {vol_ratio:.2f} < {SHADOW_VOL_MIN})")

    side = None
    sl = 0.0
    if bias == "long":
        if close <= don_high:
            blocked.append("pas de cassure haussière du canal 20")
        if close <= ema21:
            blocked.append("prix sous l'EMA21 15m")
        if not blocked:
            side = "long"
            sl = don_low
    else:
        if close >= don_low:
            blocked.append("pas de cassure baissière du canal 20")
        if close >= ema21:
            blocked.append("prix au-dessus de l'EMA21 15m")
        if not blocked:
            side = "short"
            sl = don_high

    if side is None:
        return {"side": None, "blocked_by": blocked, "bias": bias}

    # Stop borné entre 0,5 et 3 ATR.
    risk = abs(close - sl)
    min_risk, max_risk = SHADOW_MIN_STOP_ATR * atr, SHADOW_MAX_STOP_ATR * atr
    if risk < min_risk:
        sl = close - min_risk if side == "long" else close + min_risk
        risk = min_risk
    elif risk > max_risk:
        sl = close - max_risk if side == "long" else close + max_risk
        risk = max_risk
    tp = close + SHADOW_TP_R * risk if side == "long" else close - SHADOW_TP_R * risk
    return {
        "side": side,
        "entry": close,
        "sl": sl,
        "tp": tp,
        "risk": risk,
        "blocked_by": [],
        "bias": bias,
    }


def open_shadow_position(symbol: str, sig: dict, bar_ts: int) -> dict:
    return {
        "symbol": symbol,
        "side": sig["side"],
        "entry": float(sig["entry"]),
        "sl": float(sig["sl"]),
        "initial_sl": float(sig["sl"]),
        "tp": float(sig["tp"]),
        "risk": float(sig["risk"]),
        "entry_bar_ts": int(bar_ts),
        "peak_r": 0.0,
        "be_active": False,
        "trailing_active": False,
        "last_bar_ts": int(bar_ts),
    }


def _r_at(pos: dict, price: float) -> float:
    risk = float(pos.get("risk") or 0.0)
    if risk <= 0:
        return 0.0
    if pos["side"] == "long":
        return (price - pos["entry"]) / risk
    return (pos["entry"] - price) / risk


def update_shadow_position(pos: dict, bar: dict) -> dict | None:
    """Met à jour une position ombre sur une bougie 15m clôturée.

    Retourne une ligne de journal si la position se ferme, sinon None.
    Hypothèse prudente : si stop et TP sont touchés dans la même
    bougie, le stop gagne.
    """
    bar_ts = int(bar.get("bar_ts") or 0)
    if bar_ts <= int(pos.get("last_bar_ts") or 0):
        return None
    pos["last_bar_ts"] = bar_ts

    high, low, close = _f(bar, "high"), _f(bar, "low"), _f(bar, "close")
    side = pos["side"]
    entry, risk = float(pos["entry"]), float(pos["risk"])

    # Sorties d'abord, contre le stop en vigueur au début de la bougie :
    # l'ordre intra-bougie est inconnu, on retient l'hypothèse prudente.
    sl, tp = float(pos["sl"]), float(pos["tp"])
    exit_price = None
    reason = None
    if side == "long":
        if low <= sl:
            exit_price, reason = sl, "SL"
        elif high >= tp:
            exit_price, reason = tp, "TP"
    else:
        if high >= sl:
            exit_price, reason = sl, "SL"
        elif low <= tp:
            exit_price, reason = tp, "TP"

    if exit_price is None:
        # Pic de R sur l'extrême favorable, puis BE/trailing pour la
        # bougie suivante.
        favorable = high if side == "long" else low
        pos["peak_r"] = max(float(pos.get("peak_r") or 0.0), _r_at(pos, favorable))
        if pos["peak_r"] >= SHADOW_BE_R and not pos.get("be_active"):
            pos["be_active"] = True
            pos["sl"] = entry
        if pos["peak_r"] >= SHADOW_TRAIL_FROM_R:
            pos["trailing_active"] = True
            trail_r = pos["peak_r"] - SHADOW_TRAIL_R
            trail_sl = entry + trail_r * risk if side == "long" else entry - trail_r * risk
            if side == "long":
                pos["sl"] = max(float(pos["sl"]), trail_sl)
            else:
                pos["sl"] = min(float(pos["sl"]), trail_sl)
        age_h = (bar_ts - int(pos.get("entry_bar_ts") or bar_ts)) / 3600.0
        if age_h >= SHADOW_MAX_HOURS:
            exit_price, reason = close, "TIME"
    if exit_price is None:
        return None

    if reason == "SL" and pos.get("trailing_active"):
        reason = "TRAIL"
    elif reason == "SL" and pos.get("be_active"):
        reason = "BE"
    r = _r_at(pos, exit_price)
    return {
        "symbol": pos["symbol"],
        "side": side,
        "entry": entry,
        "exit": exit_price,
        "r": round(r, 3),
        "reason": reason,
        "entry_bar_ts": int(pos.get("entry_bar_ts") or 0),
        "exit_bar_ts": bar_ts,
        "peak_r": round(float(pos.get("peak_r") or 0.0), 3),
        "shadow": "momentum_v1",
    }


def shadow_stats(journal: list[dict]) -> dict:
    closed = [j for j in journal if isinstance(j, dict)]
    n = len(closed)
    total_r = sum(float(j.get("r") or 0.0) for j in closed)
    wins = sum(1 for j in closed if float(j.get("r") or 0.0) > 0)
    return {
        "closed": n,
        "wins": wins,
        "total_r": round(total_r, 3),
        "expectancy_r": round(total_r / n, 3) if n else 0.0,
        "activation_ready": bool(n >= 30 and n and total_r / n > 0),
    }
