import json
import os
import time
import requests

HL_INFO_URL = os.getenv("HL_INFO_URL", "https://api.hyperliquid.xyz/info").strip()
BEST_TRADER_FILE = os.getenv("BEST_TRADER_FILE", "best_trader.json").strip()
COPY_TARGET_ADDRESS_ENV = os.getenv("COPY_TARGET_ADDRESS", "").strip()
COPY_RISK_MULTIPLIER = float(os.getenv("COPY_RISK_MULTIPLIER", "1.0"))
COPY_MIN_ORDER_USDC = float(os.getenv("COPY_MIN_ORDER_USDC", "12.0"))


def load_target_trader_info() -> dict | None:
    if COPY_TARGET_ADDRESS_ENV:
        return {
            "address": COPY_TARGET_ADDRESS_ENV,
            "score": None,
            "roi_month_pct": None,
            "win_rate_pct": None,
        }
    try:
        if os.path.exists(BEST_TRADER_FILE):
            with open(BEST_TRADER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
                if data[0].get("address"):
                    return data[0]
            elif isinstance(data, dict) and data.get("address"):
                return data
    except Exception:
        pass
    return None


def fetch_wallet_positions_and_equity(address: str) -> tuple[float, dict]:
    resp = requests.post(
        HL_INFO_URL,
        json={"type": "clearinghouseState", "user": address},
        timeout=12,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    margin = data.get("marginSummary") or {}
    equity = float(margin.get("accountValue") or 0.0)

    positions = {}
    for ap in data.get("assetPositions") or []:
        pos = (ap or {}).get("position") or {}
        coin = str(pos.get("coin") or "").strip().upper()
        szi = float(pos.get("szi") or 0.0)
        if not coin or szi == 0.0:
            continue
        entry_px = float(pos.get("entryPx") or 0.0)
        pos_val = abs(float(pos.get("positionValue") or (abs(szi) * entry_px)))
        positions[coin] = {
            "coin": coin,
            "side": "long" if szi > 0 else "short",
            "size": szi,
            "entry_px": entry_px,
            "notional": pos_val,
        }
    return equity, positions


def fetch_all_mids() -> dict:
    resp = requests.post(HL_INFO_URL, json={"type": "allMids"}, timeout=10)
    resp.raise_for_status()
    raw = resp.json() or {}
    mids = {}
    for k, v in raw.items():
        try:
            mids[str(k).strip().upper()] = float(v)
        except Exception:
            continue
    return mids


def normalize_coin_key(symbol_or_coin: str) -> str:
    base = str(symbol_or_coin or "").split("/")[0].strip().upper()
    return base


def compute_copy_targets(
    my_equity_usdc: float,
    max_leverage_cap: float,
    max_notional_cap: float,
    target_address: str | None = None,
) -> dict:
    trader_info = load_target_trader_info()
    addr = (target_address or (trader_info or {}).get("address") or "").strip()
    if not addr:
        return {
            "ok": False,
            "reason": "Aucune adresse trader cible configurée (best_trader.json absent ou COPY_TARGET_ADDRESS vide)",
            "target_address": None,
            "trader_info": None,
            "targets": {},
        }

    if my_equity_usdc <= 0:
        return {
            "ok": False,
            "reason": "Capital personnel nul ou indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "targets": {},
        }

    target_equity, target_positions = fetch_wallet_positions_and_equity(addr)
    if target_equity <= 0:
        return {
            "ok": False,
            "reason": f"Capital du trader {addr[:10]}... indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "targets": {},
        }

    mids = fetch_all_mids()
    targets = {}

    for coin, p in target_positions.items():
        px = float(p.get("entry_px") or 0.0)
        if coin in mids and mids[coin] > 0:
            px = mids[coin]
        if px <= 0:
            continue

        notional_target = float(p.get("notional") or (abs(float(p["size"])) * px))
        signed_notional_target = notional_target if float(p["size"]) > 0 else -notional_target

        # Poids de la position par rapport au capital du trader cible
        weight = signed_notional_target / target_equity
        scaled_weight = weight * COPY_RISK_MULTIPLIER

        # Plafonnement par rapport à ton levier autorisé
        lev_cap = max(float(max_leverage_cap or 1.0), 1.0)
        capped_weight = max(-lev_cap, min(lev_cap, scaled_weight))

        desired_signed_notional = my_equity_usdc * capped_weight
        if max_notional_cap and max_notional_cap > 0:
            if desired_signed_notional > max_notional_cap:
                desired_signed_notional = max_notional_cap
            elif desired_signed_notional < -max_notional_cap:
                desired_signed_notional = -max_notional_cap

        if abs(desired_signed_notional) < COPY_MIN_ORDER_USDC:
            continue

        side = "long" if desired_signed_notional > 0 else "short"
        desired_contracts = abs(desired_signed_notional) / px

        targets[coin] = {
            "coin": coin,
            "side": side,
            "target_weight_pct": round(weight * 100.0, 2),
            "my_weight_pct": round(capped_weight * 100.0, 2),
            "desired_notional_usdc": round(abs(desired_signed_notional), 2),
            "desired_contracts": desired_contracts,
            "reference_price": px,
            "target_equity": round(target_equity, 2),
            "ts": int(time.time()),
        }

    return {
        "ok": True,
        "reason": "OK",
        "target_address": addr,
        "trader_info": trader_info,
        "target_equity": round(target_equity, 2),
        "targets": targets,
    }
