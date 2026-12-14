import json
import os
import time
import requests

HL_INFO_URL = os.getenv("HL_INFO_URL", "https://api.hyperliquid.xyz/info").strip()
BEST_TRADER_FILE = os.getenv("BEST_TRADER_FILE", "best_trader.json").strip()
COPY_TARGET_ADDRESS_ENV = os.getenv("COPY_TARGET_ADDRESS", "").strip()
COPY_RISK_MULTIPLIER = float(os.getenv("COPY_RISK_MULTIPLIER", "0.75"))
COPY_MIN_ORDER_USDC = float(os.getenv("COPY_MIN_ORDER_USDC", "15.0"))
COPY_ANY_ASSET = os.getenv("COPY_ANY_ASSET", "false").lower() == "true"

# Actifs/identifiants à ignorer (spot @..., index numériques bruts comme 10142, etc.)
IGNORED_COINS = {
    c.strip().upper()
    for c in os.getenv("COPY_IGNORED_COINS", "10142").split(",")
    if c.strip()
}


def is_ignored_or_spot_coin(coin: str) -> bool:
    c = str(coin or "").strip().upper()
    if not c:
        return True
    if c in IGNORED_COINS:
        return True
    if c.startswith("@") or c.isdigit() or c.startswith("ASSET="):
        return True
    if "/" in c and ":USDC" not in c and ":USD" not in c:
        return True
    return False


def is_gold_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    return any(k in c for k in ("GOLD", "XAU", "PAXG", "XAUT"))


def is_btc_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    base = c.split(":")[-1].split("/")[0].split("-")[0]
    return base in ("BTC", "WBTC")


def _hl_post(payload: dict, timeout: int = 12):
    resp = requests.post(HL_INFO_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _list_perp_dexs() -> list[str]:
    dex_names: list[str] = []
    try:
        raw_dexs = _hl_post({"type": "perpDexs"}, timeout=8)
        if isinstance(raw_dexs, list):
            for item in raw_dexs:
                name = ""
                if isinstance(item, str):
                    name = item.strip()
                elif isinstance(item, dict):
                    name = str(item.get("name") or item.get("dex") or "").strip()
                if name and name not in dex_names:
                    dex_names.append(name)
    except Exception:
        pass
    return dex_names


def load_target_trader_for_asset(asset_mode: str = "ALL") -> dict | None:
    """
    Charge le wallet cible depuis COPY_TARGET_ADDRESS ou best_trader.json.
    """
    if COPY_TARGET_ADDRESS_ENV:
        return {
            "address": COPY_TARGET_ADDRESS_ENV,
            "specialty": asset_mode or "ALL",
        }
    try:
        if os.path.exists(BEST_TRADER_FILE):
            with open(BEST_TRADER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if isinstance(data.get("best_trader"), dict) and data["best_trader"].get("address"):
                    return data["best_trader"]
                key = "best_gold" if asset_mode == "GOLD" else "best_btc"
                chosen = data.get(key)
                if isinstance(chosen, dict) and chosen.get("address"):
                    return chosen
                alt = data.get("best_btc" if asset_mode == "GOLD" else "best_gold")
                if isinstance(alt, dict) and alt.get("address"):
                    return alt
            elif isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
                if data[0].get("address"):
                    return data[0]
    except Exception:
        pass
    return None


def _extract_positions_from_state(state: dict, positions_out: dict) -> float:
    if not isinstance(state, dict):
        return 0.0
    margin = state.get("marginSummary") or state.get("crossMarginSummary") or {}
    equity = float(margin.get("accountValue") or 0.0)

    for ap in state.get("assetPositions") or []:
        pos = (ap or {}).get("position") or {}
        coin = str(pos.get("coin") or "").strip().upper()
        szi = float(pos.get("szi") or 0.0)
        if not coin or szi == 0.0:
            continue
        if is_ignored_or_spot_coin(coin):
            continue
        entry_px = float(pos.get("entryPx") or 0.0)
        pos_val = abs(float(pos.get("positionValue") or (abs(szi) * entry_px)))
        positions_out[coin] = {
            "coin": coin,
            "side": "long" if szi > 0 else "short",
            "size": szi,
            "entry_px": entry_px,
            "notional": pos_val,
        }
    return equity


def fetch_wallet_positions_and_equity(address: str) -> tuple[float, dict]:
    positions = {}
    main_state = _hl_post({"type": "clearinghouseState", "user": address}, timeout=12)
    equity = _extract_positions_from_state(main_state, positions)

    for dex_name in _list_perp_dexs():
        try:
            sub_state = _hl_post(
                {"type": "clearinghouseState", "user": address, "dex": dex_name},
                timeout=8,
            )
            sub_eq = _extract_positions_from_state(sub_state, positions)
            if equity <= 0 and sub_eq > 0:
                equity = sub_eq
        except Exception:
            continue

    return equity, positions


def fetch_all_mids() -> dict:
    mids = {}
    try:
        raw = _hl_post({"type": "allMids"}, timeout=10)
        if isinstance(raw, dict):
            for k, v in raw.items():
                try:
                    mids[str(k).strip().upper()] = float(v)
                except Exception:
                    continue
    except Exception:
        pass

    for dex_name in _list_perp_dexs():
        try:
            sub_raw = _hl_post({"type": "allMids", "dex": dex_name}, timeout=8)
            if isinstance(sub_raw, dict):
                for k, v in sub_raw.items():
                    try:
                        mids[str(k).strip().upper()] = float(v)
                    except Exception:
                        continue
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
    allowed_asset: str = "ALL",
    target_address: str | None = None,
    any_asset: bool | None = None,
) -> dict:
    """
    Calcule les positions perp proportionnelles depuis le wallet cible,
    en filtrant les actifs spot ou exclus (ex: asset=10142).
    """
    allow_all = COPY_ANY_ASSET if any_asset is None else bool(any_asset)
    trader_info = load_target_trader_for_asset(allowed_asset)
    addr = (target_address or (trader_info or {}).get("address") or "").strip()
    if not addr:
        return {
            "ok": False,
            "reason": "Aucun trader cible configuré dans best_trader.json ou COPY_TARGET_ADDRESS",
            "target_address": None,
            "trader_info": None,
            "raw_positions_count": 0,
            "raw_coins": [],
            "targets": {},
        }

    if my_equity_usdc <= 0:
        return {
            "ok": False,
            "reason": "Capital personnel nul ou indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "raw_positions_count": 0,
            "raw_coins": [],
            "targets": {},
        }

    target_equity, target_positions = fetch_wallet_positions_and_equity(addr)
    raw_coins = list(target_positions.keys())
    if target_equity <= 0:
        return {
            "ok": False,
            "reason": f"Capital du trader {addr[:10]}... indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "raw_positions_count": len(target_positions),
            "raw_coins": raw_coins,
            "targets": {},
        }

    mids = fetch_all_mids()
    targets = {}

    for coin, p in target_positions.items():
        if is_ignored_or_spot_coin(coin):
            continue

        if not allow_all:
            if allowed_asset == "GOLD" and not is_gold_coin(coin):
                continue
            if allowed_asset == "BTC" and not is_btc_coin(coin):
                continue

        px = float(p.get("entry_px") or 0.0)
        base_coin = coin.split(":")[-1]
        if coin in mids and mids[coin] > 0:
            px = mids[coin]
        elif base_coin in mids and mids[base_coin] > 0:
            px = mids[base_coin]
        if px <= 0:
            continue

        notional_target = float(p.get("notional") or (abs(float(p["size"])) * px))
        signed_notional_target = notional_target if float(p["size"]) > 0 else -notional_target

        weight = signed_notional_target / target_equity
        scaled_weight = weight * COPY_RISK_MULTIPLIER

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
            "asset_mode": "ALL" if allow_all else allowed_asset,
            "side": side,
            "target_weight_pct": round(weight * 100.0, 2),
            "my_weight_pct": round((abs(desired_signed_notional) / my_equity_usdc) * 100.0, 2),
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
        "raw_positions_count": len(target_positions),
        "raw_coins": raw_coins,
        "targets": targets,
    }


load_target_trader_info = load_target_trader_for_asset
