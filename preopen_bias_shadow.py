"""Variante « biais 15h » en ombre uniquement — aucun ordre réel.

Contexte (2026-12-24) : l'OCO réel attend la cassure du range
14:30-15:30 Paris, donc entre après le début du mouvement. L'utilisateur
a observé que l'affaiblissement était lisible dès 15:00 et a demandé de
préparer une variante directionnelle à 15:00, en SHADOW d'abord.

Règles pré-enregistrées :
- BTC, jours de semaine (Paris), évaluation une fois entre 15:00 et
  15:10 Paris sur les bougies 1m 14:30-15:00.
- Score de biais (votes -1/+1) : pente de régression des clôtures,
  structure (2e moitié vs 1re : HH/HL ou LH/LL), position de la
  clôture dans le range, RSI7 15m existant (>55 / <45). L'ADX 15m
  existant ne donne pas de direction : il amplifie le score de ±1
  seulement si >= 15 et score déjà non nul. |score| < 2 => neutre,
  aucun trade ombre (journalisé quand même).
- Entrée théorique = dernière clôture avant 15:00, dans le sens du
  biais. Stop = bord opposé du range 14:30-15:00, distance plancher
  0,35 % (même plancher que l'OCO). TP = 2R. Sortie forcée 17:30
  Paris au prix de la dernière bougie <= 17:30.
- Simulation sur bougies 1m : si stop et TP touchés dans la même
  bougie, stop prioritaire (prudent). Frais aller-retour 0,07 %
  (mesurés BTC) déduits en R.
- Comparaison quotidienne avec l'OCO réel (journal us_open_oco) :
  même date, sens, résultat R si connu.

Aucune fonction ne touche à l'exchange. Activation réelle interdite
sans décision explicite de l'utilisateur après mesure.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

PARIS_TZ = ZoneInfo("Europe/Paris")
BIAS_START = time(14, 30)
DECISION_TIME = time(15, 0)
DECISION_GRACE_MINUTES = 10
EXIT_TIME = time(17, 30)
MIN_STOP_PCT = 0.35
TP_R_MULTIPLE = 2.0
ROUNDTRIP_FEE_PCT = 0.07
MIN_SCORE = 2
ADX_AMPLIFY_MIN = 15.0


def _aware_utc(now) -> datetime:
    if hasattr(now, "to_pydatetime"):
        now = now.to_pydatetime()
    if not isinstance(now, datetime):
        raise TypeError("now doit être un datetime")
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def session_window(now_utc) -> dict:
    now = _aware_utc(now_utc)
    paris_now = now.astimezone(PARIS_TZ)
    day = paris_now.date()

    def at(t: time) -> datetime:
        return datetime.combine(day, t, tzinfo=PARIS_TZ).astimezone(timezone.utc)

    decision = at(DECISION_TIME)
    return {
        "date_paris": day.isoformat(),
        "is_weekday": day.weekday() < 5,
        "now_utc": now,
        "bias_start_utc": at(BIAS_START),
        "decision_utc": decision,
        "decision_end_utc": decision + timedelta(minutes=DECISION_GRACE_MINUTES),
        "exit_utc": at(EXIT_TIME),
        "in_decision_window": decision <= now <= decision + timedelta(minutes=DECISION_GRACE_MINUTES),
        "past_exit": now >= at(EXIT_TIME),
    }


def _rows(candles, start_utc, end_utc):
    start_ms = int(_aware_utc(start_utc).timestamp() * 1000)
    end_ms = int(_aware_utc(end_utc).timestamp() * 1000)
    rows = []
    for c in candles or []:
        try:
            ts, o, h, l, cl = int(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4])
        except (TypeError, ValueError, IndexError):
            continue
        if start_ms <= ts < end_ms and h >= l > 0 and cl > 0:
            rows.append((ts, o, h, l, cl))
    rows.sort()
    return rows


def evaluate_bias(candles_1m, bias_start_utc, decision_utc,
                  rsi7_15m: float | None = None,
                  adx_15m: float | None = None) -> dict | None:
    """Score de biais 14:30-15:00. None si couverture insuffisante."""
    rows = _rows(candles_1m, bias_start_utc, decision_utc)
    if len(rows) < 25:
        return None
    start_ms = int(_aware_utc(bias_start_utc).timestamp() * 1000)
    end_ms = int(_aware_utc(decision_utc).timestamp() * 1000)
    if rows[0][0] > start_ms + 2 * 60_000 or rows[-1][0] < end_ms - 2 * 60_000:
        return None
    closes = [r[4] for r in rows]
    range_high = max(r[2] for r in rows)
    range_low = min(r[3] for r in rows)
    if range_high <= range_low:
        return None
    entry = closes[-1]
    votes: dict[str, int] = {}

    # Pente de régression linéaire, normalisée en % sur la fenêtre.
    n = len(closes)
    mean_x = (n - 1) / 2.0
    mean_y = sum(closes) / n
    denom = sum((i - mean_x) ** 2 for i in range(n)) or 1.0
    slope = sum((i - mean_x) * (closes[i] - mean_y) for i in range(n)) / denom
    slope_pct = slope * (n - 1) / entry * 100.0
    votes["slope"] = 1 if slope_pct > 0.05 else (-1 if slope_pct < -0.05 else 0)

    half = n // 2
    first, second = rows[:half], rows[half:]
    hh = max(r[2] for r in second) > max(r[2] for r in first)
    hl = min(r[3] for r in second) > min(r[3] for r in first)
    lh = max(r[2] for r in second) < max(r[2] for r in first)
    ll = min(r[3] for r in second) < min(r[3] for r in first)
    votes["structure"] = 1 if (hh and hl) else (-1 if (lh and ll) else 0)

    pos_in_range = (entry - range_low) / (range_high - range_low)
    votes["range_position"] = 1 if pos_in_range >= 0.65 else (-1 if pos_in_range <= 0.35 else 0)

    rsi = float(rsi7_15m) if rsi7_15m is not None else 50.0
    votes["rsi7_15m"] = 1 if rsi > 55 else (-1 if rsi < 45 else 0)

    score = sum(votes.values())
    adx = float(adx_15m) if adx_15m is not None else 0.0
    if adx >= ADX_AMPLIFY_MIN and score != 0:
        votes["adx_amplify"] = 1 if score > 0 else -1
        score += votes["adx_amplify"]

    side = None
    if score >= MIN_SCORE:
        side = "long"
    elif score <= -MIN_SCORE:
        side = "short"

    result = {
        "side": side, "score": score, "votes": votes,
        "slope_pct": round(slope_pct, 4),
        "range_high": range_high, "range_low": range_low,
        "entry": entry, "pos_in_range": round(pos_in_range, 3),
        "rsi7_15m": rsi, "adx_15m": adx, "candles": n,
    }
    if side:
        floor = entry * MIN_STOP_PCT / 100.0
        if side == "long":
            stop = min(range_low, entry - floor)
            risk = entry - stop
            tp = entry + TP_R_MULTIPLE * risk
        else:
            stop = max(range_high, entry + floor)
            risk = stop - entry
            tp = entry - TP_R_MULTIPLE * risk
        result.update({"stop": stop, "tp": tp, "risk_dist": risk,
                       "stop_pct": risk / entry * 100.0})
    return result


def open_shadow(date_paris: str, bias: dict) -> dict:
    return {
        "source": "preopen_bias_shadow", "date_paris": date_paris,
        "status": "open", "side": bias["side"], "score": bias["score"],
        "votes": dict(bias["votes"]), "slope_pct": bias["slope_pct"],
        "rsi7_15m": bias["rsi7_15m"], "adx_15m": bias["adx_15m"],
        "range_high": bias["range_high"], "range_low": bias["range_low"],
        "entry": bias["entry"], "stop": bias["stop"], "tp": bias["tp"],
        "risk_dist": bias["risk_dist"], "stop_pct": bias["stop_pct"],
    }


def _close(pos: dict, exit_price: float, reason: str, exit_ts_ms: int) -> dict:
    sign = 1.0 if pos["side"] == "long" else -1.0
    gross_r = sign * (exit_price - pos["entry"]) / pos["risk_dist"]
    fee_r = (pos["entry"] * ROUNDTRIP_FEE_PCT / 100.0) / pos["risk_dist"]
    return {**pos, "status": "closed", "exit": exit_price, "reason": reason,
            "exit_ts_ms": exit_ts_ms, "gross_r": round(gross_r, 4),
            "fee_r": round(fee_r, 4), "r": round(gross_r - fee_r, 4)}


def update_shadow(pos: dict, candles_1m, decision_utc, exit_utc,
                  now_utc) -> dict | None:
    """Clôture simulée si stop/TP touché ou 17:30 atteint, sinon None."""
    rows = _rows(candles_1m, decision_utc,
                 _aware_utc(exit_utc) + timedelta(minutes=1))
    side = pos["side"]
    for ts, _o, h, l, cl in rows:
        if side == "long":
            if l <= pos["stop"]:
                return _close(pos, pos["stop"], "SL", ts)
            if h >= pos["tp"]:
                return _close(pos, pos["tp"], "TP", ts)
        else:
            if h >= pos["stop"]:
                return _close(pos, pos["stop"], "SL", ts)
            if l <= pos["tp"]:
                return _close(pos, pos["tp"], "TP", ts)
    if _aware_utc(now_utc) >= _aware_utc(exit_utc) and rows:
        ts, _o, _h, _l, cl = rows[-1]
        return _close(pos, cl, "TIME_1730", ts)
    return None


def compare_with_oco(shadow_closed: dict, oco_journal: list[dict]) -> dict:
    """Compare au résultat OCO réel du même jour (date NY ~ date Paris)."""
    date = str(shadow_closed.get("date_paris") or "")
    oco_r = None
    oco_side = None
    for row in oco_journal or []:
        if str(row.get("date_ny") or "") != date:
            continue
        if row.get("side") in ("long", "short"):
            oco_side = row["side"]
        for key in ("r", "net_r", "r_multiple"):
            if isinstance(row.get(key), (int, float)):
                oco_r = float(row[key])
    return {
        "date_paris": date, "shadow_side": shadow_closed.get("side"),
        "shadow_r": shadow_closed.get("r"), "oco_side": oco_side,
        "oco_r": oco_r,
        "same_direction": (oco_side == shadow_closed.get("side")) if oco_side else None,
        "delta_r": (round(float(shadow_closed["r"]) - oco_r, 4)
                    if oco_r is not None and shadow_closed.get("r") is not None else None),
    }


def shadow_stats(journal: list[dict]) -> dict:
    closed = [j for j in journal or [] if j.get("status") == "closed"
              and isinstance(j.get("r"), (int, float))]
    n = len(closed)
    total = sum(float(j["r"]) for j in closed)
    return {"closed": n, "total_r": round(total, 4),
            "expectancy_r": round(total / n, 4) if n else None,
            "wins": sum(1 for j in closed if float(j["r"]) > 0)}
