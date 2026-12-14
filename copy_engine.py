import json
import os
import time
import requests

HL_INFO_URL = os.getenv("HL_INFO_URL", "https://api.hyperliquid.xyz/info").strip()
BEST_TRADER_FILE = os.getenv("BEST_TRADER_FILE", "best_trader.json").strip()
COPY_TARGET_ADDRESS_ENV = os.getenv("COPY_TARGET_ADDRESS", "").strip()
COPY_RISK_MULTIPLIER = float(os.getenv("COPY_RISK_MULTIPLIER", "1.0"))
COPY_MIN_ORDER_USDC = float(os.getenv("COPY_MIN_ORDER_USDC", "12.0"))


def is_gold_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    return any(k in c for k in ("GOLD", "XAU", "PAXG", "XAUT"))


def is_btc_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    base = c.split(":")[-1].split("/")[0].split("-")[0]
    return base == "BTC" or base == "WBTC"


def hl_post(payload: dict, timeout: int = 12):
    resp = requests.post(HL_INFO_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def load_target_trader_for_asset(asset_mode: str) -> dict | None:
    """
    asset_mode: 'GOLD' (semaine) ou 'BTC' (week-end)
    """
    if COPY_TARGET_ADDRESS_ENV:
        return {
            "address": COPY_TARGET_ADDRESS_ENV,
            "specialty": asset_mode,
        }
    try:
        if os.path.exists(BEST_TRADER_FILE):
            with open(BEST_TRADER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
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
    main_state = hl_post({"type": "clearinghouseState", "user": address}, timeout=12)
    equity = _extract_positions_from_state(main_state, positions)

    # Vérifier également les éventuels DEX HIP-3 (ex: xyz pour GOLD/matières premières)
    try:
        dexs = hl_post({"type": "perpDexs"}, timeout=8)
        if isinstance(dexs, list):
            for dex_item in dexs:
                dex_name = ""
                if isinstance(dex_item, str):
                    dex_name = dex_item.strip()
                elif isinstance(dex_item, dict):
                    dex_name = str(dex_item.get("name") or dex_item.get("dex") or "").strip()
                if not dex_name:
                    continue
                try:
                    sub_state = hl_post(
                        {"type": "clearinghouseState", "user": address, "dex": dex_name},
                        timeout=8,
                    )
                    sub_eq = _extract_positions_from_state(sub_state, positions)
                    if equity <= 0 and sub_eq > 0:
                        equity = sub_eq
                except Exception:
                    continue
    except Exception:
        pass

    return equity, positions


def fetch_all_mids() -> dict:
    mids = {}
    try:
        raw = hl_post({"type": "allMids"}, timeout=10)
        if isinstance(raw, dict):
            for k, v in raw.items():
                try:
                    mids[str(k).strip().upper()] = float(v)
                except Exception:
                    continue
    except Exception:
        pass

    try:
        dexs = hl_post({"type": "perpDexs"}, timeout=8)
        if isinstance(dexs, list):
            for dex_item in dexs:
                dex_name = dex_item.strip() if isinstance(dex_item, str) else str((dex_item or {}).get("name") or "").strip()
                if not dex_name:
                    continue
                try:
                    sub_raw = hl_post({"type": "allMids", "dex": dex_name}, timeout=8)
                    if isinstance(sub_raw, dict):
                        for k, v in sub_raw.items():
                            try:
                                mids[str(k).strip().upper()] = float(v)
                            except Exception:
                                continue
                except Exception:
                    continue
    except Exception:
        pass

    return mids


def normalize_coin_key(symbol_or_coin: str) -> str:
    base = str(symbol_or_coin or "").split("/")[0].strip().upper()
    return base


def compute_copy_targets(
    my_equity_usdc: float,
    max_leverage_cap: float,
    max_notional_cap: float,
    allowed_asset: str,
    target_address: str | None = None,
) -> dict:
    """
    allowed_asset: 'GOLD' (semaine) ou 'BTC' (week-end)
    """
    trader_info = load_target_trader_for_asset(allowed_asset)
    addr = (target_address or (trader_info or {}).get("address") or "").strip()
    if not addr:
        return {
            "ok": False,
            "reason": f"Aucun trader spécialiste {allowed_asset} trouvé dans best_trader.json",
            "target_address": None,
            "trader_info": None,
            "raw_positions_count": 0,
            "targets": {},
        }

    if my_equity_usdc <= 0:
        return {
            "ok": False,
            "reason": "Capital personnel nul ou indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "raw_positions_count": 0,
            "targets": {},
        }

    target_equity, target_positions = fetch_wallet_positions_and_equity(addr)
    if target_equity <= 0:
        return {
            "ok": False,
            "reason": f"Capital du trader {addr[:10]}... indisponible",
            "target_address": addr,
            "trader_info": trader_info,
            "raw_positions_count": 0,
            "targets": {},
        }

    mids = fetch_all_mids()
    targets = {}
    matched_coins = []

    for coin, p in target_positions.items():
        if allowed_asset == "GOLD" and not is_gold_coin(coin):
            continue
        if allowed_asset == "BTC" and not is_btc_coin(coin):
            continue

        matched_coins.append(coin)
        px = float(p.get("entry_px") or 0.0)
        if coin in mids and mids[coin] > 0:
            px = mids[coin]
        elif coin.split(":")[-1] in mids and mids[coin.split(":")[-1]] > 0:
            px = mids[coin.split(":")[-1]]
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
            if my_equity_usdc * lev_cap * 0.85 >= COPY_MIN_ORDER_USDC:
                desired_signed_notional = COPY_MIN_ORDER_USDC if signed_notional_target > 0 else -COPY_MIN_ORDER_USDC
            else:
                continue

        side = "long" if desired_signed_notional > 0 else "short"
        desired_contracts = abs(desired_signed_notional) / px

        targets[allowed_asset] = {
            "coin": coin,
            "asset_mode": allowed_asset,
            "side": side,
            "target_weight_pct": round(weight * 100.0, 2),
            "my_weight_pct": round((abs(desired_signed_notional) / my_equity_usdc) * 100.0, 2),
            "desired_notional_usdc": round(abs(desired_signed_notional), 2),
            "desired_contracts": desired_contracts,
            "reference_price": px,
            "target_equity": round(target_equity, 2),
            "ts": int(time.time()),
        }

    open_coins_list = list(target_positions.keys())
    return {
        "ok": True,
        "reason": "OK" if targets else f"Pos wallet ({','.join(open_coins_list) or 'aucune'}) hors filtre {allowed_asset}",
        "target_address": addr,
        "trader_info": trader_info,
        "target_equity": round(target_equity, 2),
        "raw_positions_count": len(target_positions),
        "raw_coins": open_coins_list,
        "matched_coins": matched_coins,
        "targets": targets,
    }


load_target_trader_info = load_target_trader_for_asset
