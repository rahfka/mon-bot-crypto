"""OCO pré-ouverture US (variante B-large) — logique pure, aucun exchange.

Règle demandée explicitement par l'utilisateur le 2026-12-23 pour du réel
(décision contraire à la recommandation shadow de l'étude) :
- BTC uniquement, jours de semaine, ouverture US 9:30 America/New_York
  (15:30 Paris en hiver ; la conversion suit le DST américain).
- À l'ouverture, deux ordres stop d'entrée : achat au-dessus du range
  8:30-9:30 NY +0,05 %, vente en dessous -0,05 %, valables jusqu'à
  10:30 NY. Le premier déclenché annule l'autre.
- Stop au bord opposé du range (distance plancher 0,35 % de l'entrée),
  take-profit 2R, sortie forcée 11:30 NY, 1 trade/jour maximum.
- Risque 0,5 % du capital par trade, notionnel plafonné à 150 USDC.

Preuve historique (étude 2026-12-23, 37 jours de semaine BTC) :
expectancy +0,07 R/trade, NON prouvée (incertitude ±0,3 R), whipsaw
30 % des déclenchements. Perte max par trade ≈ 0,5 % du capital + frais
et slippage. L'activation reste derrière US_OPEN_OCO_ENABLED=false par
défaut dans bot.py : ce module ne place aucun ordre.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
PARIS_TZ = ZoneInfo("Europe/Paris")

RANGE_MINUTES = 60
BREAKOUT_BUFFER_PCT = 0.05  # ±0,05 % au-delà des bornes du range
MIN_STOP_PCT = 0.35  # plancher de distance de stop (% du prix d'entrée)
TP_R_MULTIPLE = 2.0
RISK_PCT_PER_TRADE = 0.5
MAX_NOTIONAL_USDC = 150.0
MIN_NOTIONAL_USDC = 10.0  # minimum Hyperliquid
PLACEMENT_GRACE_MINUTES = 15  # pose tolérée jusqu'à 9:45 NY (scan/redémarrage)

OPEN_TIME = time(9, 30)
EXPIRY_TIME = time(10, 30)
EXIT_TIME = time(11, 30)


def _aware_utc(now) -> datetime:
    """Normalise datetime/pandas Timestamp en datetime aware UTC."""
    if hasattr(now, "to_pydatetime"):
        now = now.to_pydatetime()
    if not isinstance(now, datetime):
        raise TypeError("now doit être un datetime")
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def session_window(now_utc) -> dict:
    """Fenêtre de session du jour NY courant pour un instant UTC donné.

    Retourne les bornes en datetimes aware UTC + drapeaux d'étape.
    Le week-end NY, ``is_weekday`` vaut False (aucune pose).
    """
    now = _aware_utc(now_utc)
    ny_now = now.astimezone(NY_TZ)
    day = ny_now.date()

    def at(t: time) -> datetime:
        return datetime.combine(day, t, tzinfo=NY_TZ).astimezone(timezone.utc)

    open_dt = at(OPEN_TIME)
    expiry_dt = at(EXPIRY_TIME)
    exit_dt = at(EXIT_TIME)
    range_start = open_dt - timedelta(minutes=RANGE_MINUTES)
    placement_end = open_dt + timedelta(minutes=PLACEMENT_GRACE_MINUTES)
    return {
        "date_ny": day.isoformat(),
        "weekday_ny": int(day.weekday()),
        "is_weekday": int(day.weekday()) < 5,
        "now_utc": now,
        "range_start_utc": range_start,
        "open_utc": open_dt,
        "placement_end_utc": placement_end,
        "expiry_utc": expiry_dt,
        "exit_utc": exit_dt,
        "in_placement_window": open_dt <= now <= placement_end,
        "past_expiry": now >= expiry_dt,
        "past_exit": now >= exit_dt,
    }


def range_from_candles(candles, range_start_utc, open_utc) -> dict | None:
    """Range [range_start, open) depuis des bougies ccxt [ts, o, h, l, c, v].

    Exige une couverture quasi complète (≥ 50 bougies 1m sur 60, première
    au plus 2 min après le début, dernière au plus 2 min avant
    l'ouverture) : un range tronqué donnerait de fausses bornes.
    """
    start_ms = int(_aware_utc(range_start_utc).timestamp() * 1000)
    open_ms = int(_aware_utc(open_utc).timestamp() * 1000)
    rows = []
    for c in candles or []:
        try:
            ts = int(c[0])
            high = float(c[2])
            low = float(c[3])
        except (TypeError, ValueError, IndexError):
            continue
        if start_ms <= ts < open_ms and high > 0 and low > 0 and high >= low:
            rows.append((ts, high, low))
    if len(rows) < 50:
        return None
    rows.sort()
    if rows[0][0] > start_ms + 2 * 60_000:
        return None
    if rows[-1][0] < open_ms - 2 * 60_000:
        return None
    range_high = max(r[1] for r in rows)
    range_low = min(r[2] for r in rows)
    if range_high <= range_low:
        return None
    return {
        "range_high": range_high,
        "range_low": range_low,
        "candles": len(rows),
        "first_ts_ms": rows[0][0],
        "last_ts_ms": rows[-1][0],
    }


def side_levels(side: str, range_high: float, range_low: float) -> dict:
    """Niveaux d'un côté : trigger, stop bord opposé, TP 2R.

    La distance de risque est la largeur du range (+ buffer), plancher
    0,35 % du prix d'entrée ; si le plancher s'applique, le stop est
    repoussé au-delà du bord opposé d'autant.
    """
    buffer_ratio = BREAKOUT_BUFFER_PCT / 100.0
    if side == "long":
        trigger = range_high * (1.0 + buffer_ratio)
        stop = range_low
        risk_dist = trigger - stop
        floor = trigger * MIN_STOP_PCT / 100.0
        if risk_dist < floor:
            risk_dist = floor
            stop = trigger - risk_dist
        tp = trigger + TP_R_MULTIPLE * risk_dist
    elif side == "short":
        trigger = range_low * (1.0 - buffer_ratio)
        stop = range_high
        risk_dist = stop - trigger
        floor = trigger * MIN_STOP_PCT / 100.0
        if risk_dist < floor:
            risk_dist = floor
            stop = trigger + risk_dist
        tp = trigger - TP_R_MULTIPLE * risk_dist
    else:
        raise ValueError(f"side inconnu: {side}")
    return {
        "side": side,
        "trigger": trigger,
        "stop": stop,
        "tp": tp,
        "risk_dist": risk_dist,
        "stop_pct": risk_dist / trigger * 100.0,
    }


def size_for_side(levels: dict, equity_usdc: float, free_usdc: float,
                  leverage: int, max_notional_usdc: float = MAX_NOTIONAL_USDC) -> dict:
    """Taille telle que la perte au stop vaille 0,5 % du capital.

    Plafonds : notionnel (150 par défaut) et marge libre (95 %).
    Si le notionnel de risque tombe sous le minimum exchange, on refuse
    plutôt que d'augmenter le risque.
    """
    equity = float(equity_usdc or 0.0)
    free = float(free_usdc or 0.0)
    lev = max(int(leverage or 1), 1)
    trigger = float(levels["trigger"])
    risk_dist = float(levels["risk_dist"])
    risk_usdc = equity * RISK_PCT_PER_TRADE / 100.0
    if equity <= 0 or trigger <= 0 or risk_dist <= 0 or risk_usdc <= 0:
        return {"ok": False, "reason": "capital ou niveaux invalides"}
    amount = risk_usdc / risk_dist
    notional = amount * trigger
    cap = float(max_notional_usdc or MAX_NOTIONAL_USDC)
    if cap > 0 and notional > cap:
        notional = cap
        amount = notional / trigger
    margin_cap_notional = free * lev * 0.95
    if margin_cap_notional <= 0:
        return {"ok": False, "reason": "marge libre insuffisante"}
    if notional > margin_cap_notional:
        notional = margin_cap_notional
        amount = notional / trigger
    if notional < MIN_NOTIONAL_USDC:
        return {
            "ok": False,
            "reason": f"notionnel de risque {notional:.2f} < minimum {MIN_NOTIONAL_USDC:.0f} USDC",
            "notional": notional,
        }
    actual_risk = amount * risk_dist
    return {
        "ok": True,
        "amount": amount,
        "notional": notional,
        "risk_usdc": actual_risk,
        "risk_pct": actual_risk / equity * 100.0,
        "required_margin": notional / lev,
        "leverage": lev,
    }


def build_plan(range_high: float, range_low: float, equity_usdc: float,
               free_usdc: float, leverage: int,
               max_notional_usdc: float = MAX_NOTIONAL_USDC) -> dict:
    """Plan complet deux côtés, ou refus motivé si un côté est intenable."""
    sides = {}
    for side in ("long", "short"):
        levels = side_levels(side, range_high, range_low)
        sizing = size_for_side(levels, equity_usdc, free_usdc, leverage, max_notional_usdc)
        if not sizing.get("ok"):
            return {"ok": False, "reason": f"{side}: {sizing.get('reason')}"}
        sides[side] = {**levels, **sizing}
    return {
        "ok": True,
        "range_high": float(range_high),
        "range_low": float(range_low),
        "range_width_pct": (range_high - range_low) / range_low * 100.0,
        "sides": sides,
    }


def client_order_id(date_ny: str, side: str) -> str:
    """Cloid déterministe 128 bits : retrouve nos ordres après redémarrage
    même si l'état local est perdu (adoption/refus, jamais double pose)."""
    tag = f"OCO{date_ny.replace('-', '')[2:]}{'L' if side == 'long' else 'S'}"
    return "0x" + tag.encode("ascii").hex().ljust(32, "0")


def parse_client_order_id(cloid) -> dict | None:
    raw = str(cloid or "").strip().lower()
    if not raw.startswith("0x") or len(raw) != 34:
        return None
    try:
        tag = bytes.fromhex(raw[2:]).decode("ascii", errors="ignore").rstrip("\x00")
    except ValueError:
        return None
    if len(tag) != 10 or not tag.startswith("OCO") or tag[-1] not in "LS":
        return None
    yymmdd = tag[3:9]
    if not yymmdd.isdigit():
        return None
    return {
        "date_ny": f"20{yymmdd[0:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}",
        "side": "long" if tag[-1] == "L" else "short",
    }


def net_r_multiple(net_usdc: float, risk_usdc: float) -> float:
    risk = float(risk_usdc or 0.0)
    if risk <= 0:
        return 0.0
    return float(net_usdc or 0.0) / risk
