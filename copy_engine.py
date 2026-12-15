import json
import os
import time
from typing import Any

import pandas as pd
import requests

HL_INFO_URL = os.environ.get("HL_INFO_URL", "https://api.hyperliquid.xyz/info").strip()
BEST_TRADER_FILE = os.environ.get("BEST_TRADER_FILE", "best_trader.json").strip()
COPY_CACHE_TTL_SEC = float(os.environ.get("COPY_CACHE_TTL_SEC", "15.0"))

_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "data": None,
}


def is_weekend_utc(now_utc: pd.Timestamp | None = None) -> bool:
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    return int(ts.weekday()) >= 5


def is_gold_coin(coin: str) -> bool:
    c = str(coin or "").strip().upper()
    if not c:
        return False
    return any(k in c for k in ("GOLD", "XAU", "PAXG", "XAUT"))


def is_btc_coin(coin: str) -> bool:
    c = str(coin or "").strip().upper()
    if not c:
        return False
    return c == "BTC" or c.startswith("BTC-") or c.startswith("BTC/") or c.endswith(":BTC")


def is_coin_allowed_for_schedule(
    coin: str,
    now_utc: pd.Timestamp | None = None,
    mode: str | None = None,
) -> bool:
    """Coin copiable selon le mode : GOLD_ONLY, BTC_ONLY ou ALL (or + BTC)."""
    m = str(mode or "").upper()
    if m == "ALL":
        return is_gold_coin(coin) or is_btc_coin(coin)
    if m == "BTC_ONLY":
        return is_btc_coin(coin)
    if m == "GOLD_ONLY":
        return is_gold_coin(coin)
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    if is_weekend_utc(ts):
        return is_btc_coin(coin)
    return is_gold_coin(coin)


def is_coin_for_asset(coin: str, asset: str) -> bool:
    """Le coin appartient-il à la spécialité du trader (GOLD ou BTC) ?"""
    a = str(asset or "").upper()
    if a == "BTC":
        return is_btc_coin(coin)
    if a == "GOLD":
        return is_gold_coin(coin)
    return is_gold_coin(coin) or is_btc_coin(coin)


def normalize_coin(coin: str) -> str:
    """Nom de base d'un coin Hyperliquid, sans préfixe de dex (xyz:GOLD -> GOLD)."""
    c = str(coin or "").strip().upper()
    if ":" in c:
        c = c.split(":")[-1]
    return c


def select_copy_position(
    positions: list[dict[str, Any]],
    now_utc: pd.Timestamp | None = None,
    mode: str | None = None,
    asset: str | None = None,
) -> dict[str, Any] | None:
    """Position à copier : autorisée par le planning, notionnel le plus élevé.

    Avec `asset`, seules les positions de la spécialité du trader comptent
    (un trader or ne fait pas copier son éventuel BTC, et inversement).
    """
    allowed = [
        p for p in (positions or [])
        if is_coin_allowed_for_schedule(p.get("coin") or "", now_utc=now_utc, mode=mode)
        and (asset is None or is_coin_for_asset(p.get("coin") or "", asset))
    ]
    if not allowed:
        return None
    return max(allowed, key=lambda p: abs(float(p.get("notional") or 0.0)))


def trader_holds_same_side(
    positions_by_trader: dict[str, dict[str, str]] | None,
    trader_address: str,
    coin: str,
    side: str,
) -> bool:
    """Le trader à l'origine de la copie tient-il toujours coin+sens ?

    `positions_by_trader` : {adresse: {coin_normalisé: sens}}. Sans adresse
    connue (position copiée avant ce suivi), on accepte n'importe quel
    trader suivi tenant le même coin dans le même sens.
    """
    target_coin = normalize_coin(coin)
    target_side = str(side or "").lower()
    if not target_coin or not target_side:
        return False
    book = positions_by_trader or {}
    addr = str(trader_address or "").strip().lower()
    if addr:
        coins = book.get(addr) or {}
        return str(coins.get(target_coin) or "").lower() == target_side
    return any(
        str((coins or {}).get(target_coin) or "").lower() == target_side
        for coins in book.values()
    )


def find_trader_position_for_coin(
    positions: list[dict[str, Any]],
    coin: str,
) -> dict[str, Any] | None:
    """Retrouve la position du trader sur un coin donné (comparaison normalisée)."""
    target = normalize_coin(coin)
    if not target:
        return None
    for p in positions or []:
        if normalize_coin(p.get("coin") or "") == target:
            return p
    return None


def entry_deviation_pct(current_price: float, trader_entry_price: float) -> float | None:
    """Écart (%) entre le prix actuel et le prix d'entrée du trader copié."""
    try:
        cur = float(current_price or 0.0)
        entry = float(trader_entry_price or 0.0)
    except Exception:
        return None
    if cur <= 0 or entry <= 0:
        return None
    return abs(cur - entry) / entry * 100.0


def compute_risk_notional(
    equity_usdc: float,
    risk_pct: float,
    stop_pct: float,
    max_notional: float = 0.0,
) -> float:
    """Notionnel tel que la perte au stop vaut risk_pct % du capital.

    notional = (equity * risk_pct/100) / (stop_pct/100)
    """
    try:
        equity = float(equity_usdc or 0.0)
        risk = float(risk_pct or 0.0)
        stop = float(stop_pct or 0.0)
    except Exception:
        return 0.0
    if equity <= 0 or risk <= 0 or stop <= 0:
        return 0.0
    notional = (equity * risk / 100.0) / (stop / 100.0)
    if max_notional and float(max_notional) > 0:
        notional = min(notional, float(max_notional))
    return max(0.0, notional)


def exit_confirmation_step(
    current_count: int,
    trader_has_same_side: bool,
    required: int = 2,
) -> tuple[int, bool]:
    """Machine à états de la sortie synchronisée.

    Tant que le trader garde la même position (même coin, même sens), le
    compteur retombe à 0. Sinon il s'incrémente ; à `required`
    confirmations consécutives, on sort.
    """
    req = max(1, int(required or 1))
    if trader_has_same_side:
        return 0, False
    new_count = int(current_count or 0) + 1
    return new_count, new_count >= req


def load_best_trader_payload() -> dict[str, Any]:
    if not BEST_TRADER_FILE or not os.path.exists(BEST_TRADER_FILE):
        return {}
    try:
        with open(BEST_TRADER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_target_trader_for_asset(allowed_asset: str, now_utc: pd.Timestamp | None = None) -> dict[str, Any] | None:
    payload = load_best_trader_payload()
    if not payload:
        return None
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    mode = str(allowed_asset or ("BTC_ONLY" if is_weekend_utc(ts) else "GOLD_ONLY")).upper()
    if mode == "BTC_ONLY":
        cand = payload.get("best_btc") or payload.get("best_trader")
    else:
        cand = payload.get("best_gold") or payload.get("best_trader")
    if isinstance(cand, dict) and cand.get("address"):
        return cand
    return None


def load_target_traders(mode: str) -> list[tuple[str, dict[str, Any]]]:
    """Traders suivis selon le mode : [(spécialité, infos), ...].

    ALL suit le trader or ET le trader BTC ; chaque trader ne fait copier
    que les positions de sa spécialité.
    """
    payload = load_best_trader_payload()
    if not payload:
        return []
    m = str(mode or "").upper()
    wanted = []
    if m in ("GOLD_ONLY", "ALL"):
        wanted.append(("GOLD", payload.get("best_gold") or payload.get("best_trader")))
    if m in ("BTC_ONLY", "ALL"):
        wanted.append(("BTC", payload.get("best_btc") or payload.get("best_trader")))
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set = set()
    for asset, cand in wanted:
        if isinstance(cand, dict) and cand.get("address"):
            addr = str(cand["address"]).strip().lower()
            if addr in seen:
                continue
            seen.add(addr)
            out.append((asset, cand))
    return out


def _hl_post(payload: dict[str, Any], timeout: float = 8.0) -> Any:
    resp = requests.post(HL_INFO_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def fetch_wallet_state(address: str) -> dict[str, Any]:
    addr = str(address or "").strip()
    if not addr:
        return {"account_value": 0.0, "positions": []}

    now_s = time.time()
    cache_key = f"state:{addr.lower()}"
    cached = _CACHE.get("data")
    if cached and cached.get("key") == cache_key and (now_s - float(_CACHE.get("ts") or 0.0)) < COPY_CACHE_TTL_SEC:
        return dict(cached.get("value") or {})

    positions_out: list[dict[str, Any]] = []
    account_value = 0.0

    for dex_name in ("", "xyz"):
        body: dict[str, Any] = {"type": "clearinghouseState", "user": addr}
        if dex_name:
            body["dex"] = dex_name
        try:
            raw = _hl_post(body)
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue

        margin_sum = raw.get("marginSummary") or raw.get("crossMarginSummary") or {}
        try:
            av = float(margin_sum.get("accountValue") or 0.0)
            if av > account_value:
                account_value = av
        except Exception:
            pass

        for item in raw.get("assetPositions") or []:
            pos = (item.get("position") if isinstance(item, dict) else None) or {}
            coin = str(pos.get("coin") or "").strip().upper()
            try:
                szi = float(pos.get("szi") or 0.0)
            except Exception:
                szi = 0.0
            if not coin or abs(szi) <= 0:
                continue

            side = "long" if szi > 0 else "short"
            size_abs = abs(szi)
            try:
                entry_px = float(pos.get("entryPx") or 0.0)
            except Exception:
                entry_px = 0.0
            try:
                pos_val = abs(float(pos.get("positionValue") or (size_abs * entry_px)))
            except Exception:
                pos_val = size_abs * entry_px
            ref_px = (pos_val / size_abs) if size_abs > 0 and pos_val > 0 else entry_px

            lev_obj = pos.get("leverage") or {}
            try:
                lev_val = float(lev_obj.get("value") or 1.0)
            except Exception:
                lev_val = 1.0

            positions_out.append({
                "coin": coin,
                "side": side,
                "szi": szi,
                "size": size_abs,
                "entry_price": entry_px,
                "reference_price": ref_px,
                "notional": pos_val,
                "leverage": max(1.0, lev_val),
                "dex": dex_name,
            })

    result = {"account_value": account_value, "positions": positions_out}
    _CACHE["ts"] = now_s
    _CACHE["data"] = {"key": cache_key, "value": result}
    return result


def compute_copy_targets(
    my_equity_usdc: float,
    max_leverage_cap: float = 40.0,
    max_notional_cap: float = 0.0,
    allowed_asset: str | None = None,
    target_address: str | None = None,
    any_asset: bool = False,
) -> dict[str, Any]:
    now_utc = pd.Timestamp.now("UTC")
    effective_mode = str(allowed_asset or "").upper() or (
        "BTC_ONLY" if is_weekend_utc(now_utc) else "GOLD_ONLY"
    )
    if effective_mode not in ("GOLD_ONLY", "BTC_ONLY", "ALL"):
        effective_mode = "BTC_ONLY" if is_weekend_utc(now_utc) else "GOLD_ONLY"

    # Traders candidats : adresse forcée (override) ou traders du scanner.
    if target_address:
        traders: list[tuple[str | None, dict[str, Any] | None]] = [(None, None)]
        forced_addr = str(target_address).strip()
    else:
        traders = [(asset, info) for asset, info in load_target_traders(effective_mode)]
        forced_addr = ""
    if not traders:
        return {
            "ok": False,
            "reason": "Aucun wallet cible configuré",
            "target_address": "",
            "trader_info": None,
            "targets": {},
            "candidates": [],
            "positions_by_trader": {},
            "raw_positions_count": 0,
            "raw_coins": [],
        }

    candidates: list[dict[str, Any]] = []
    positions_by_trader: dict[str, dict[str, str]] = {}
    raw_coins: list[str] = []
    raw_count = 0
    unknown_size = False

    for asset, trader_info in traders:
        addr = forced_addr or str((trader_info or {}).get("address") or "").strip()
        if not addr:
            continue
        state = fetch_wallet_state(addr)
        raw_positions = state.get("positions") or []
        book: dict[str, str] = {}
        for p0 in raw_positions:
            c0 = normalize_coin(p0.get("coin") or "")
            if c0:
                book[c0] = str(p0.get("side") or "")
        positions_by_trader[addr.lower()] = book

        filtered_positions = [
            p for p in raw_positions
            if is_coin_allowed_for_schedule(p.get("coin") or "", now_utc=now_utc, mode=effective_mode)
            and (asset is None or is_coin_for_asset(p.get("coin") or "", asset))
        ]
        raw_count += len(filtered_positions)
        raw_coins.extend(str(p.get("coin") or "") for p in filtered_positions if p.get("coin"))

        p = select_copy_position(raw_positions, now_utc=now_utc, mode=effective_mode, asset=asset)
        if p is None:
            continue

        coin = str(p.get("coin") or "").upper()
        side = str(p.get("side") or "long")
        ref_px = float(p.get("reference_price") or p.get("entry_price") or 0.0)
        trader_entry_px = float(p.get("entry_price") or 0.0)
        trader_notional = abs(float(p.get("notional") or 0.0))
        trader_equity = float(state.get("account_value") or 0.0)
        target_lev = min(float(max_leverage_cap or 40.0), max(1.0, float(p.get("leverage") or max_leverage_cap or 40.0)))

        # Taille proportionnelle : même exposition relative que le trader,
        # rapportée à mon capital (notionnel_trader / capital_trader * mon capital).
        if trader_equity <= 0 or trader_notional <= 0:
            unknown_size = True
            continue
        exposure_ratio = trader_notional / trader_equity
        desired_notional = max(0.0, float(my_equity_usdc or 0.0)) * exposure_ratio
        if max_notional_cap and max_notional_cap > 0:
            desired_notional = min(desired_notional, float(max_notional_cap))

        candidates.append({
            "coin": coin,
            "side": side,
            "reference_price": ref_px,
            "entry_price": trader_entry_px,
            "desired_notional": round(desired_notional, 2),
            "leverage": target_lev,
            "dex": str(p.get("dex") or ""),
            "trader_notional": round(trader_notional, 2),
            "trader_equity": round(trader_equity, 2),
            "exposure_ratio": round(exposure_ratio, 4),
            "trader_address": addr,
            "trader_asset": asset or "",
            "trader_info": trader_info,
        })

    if not candidates:
        reason = (
            "Capital ou notionnel du trader inconnu : copie refusée"
            if unknown_size
            else f"Aucune position {effective_mode} sur les wallets suivis"
        )
        first_addr = forced_addr or str((traders[0][1] or {}).get("address") or "")
        return {
            "ok": False,
            "reason": reason,
            "target_address": first_addr,
            "trader_info": traders[0][1],
            "targets": {},
            "candidates": [],
            "positions_by_trader": positions_by_trader,
            "raw_positions_count": raw_count,
            "raw_coins": raw_coins,
        }

    # Une seule position copiée à la fois : celle au notionnel visé le plus élevé.
    chosen = max(candidates, key=lambda c: float(c.get("desired_notional") or 0.0))
    targets = {str(chosen["coin"]): chosen}

    return {
        "ok": True,
        "reason": "",
        "target_address": str(chosen.get("trader_address") or ""),
        "trader_info": chosen.get("trader_info"),
        "targets": targets,
        "candidates": candidates,
        "positions_by_trader": positions_by_trader,
        "raw_positions_count": raw_count,
        "raw_coins": raw_coins,
    }
