import json
import os
import time
from datetime import datetime, timezone
import requests

HL_LEADERBOARD_URL = os.getenv(
    "HL_LEADERBOARD_URL", "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
).strip()
HL_INFO_URL = os.getenv("HL_INFO_URL", "https://api.hyperliquid.xyz/info").strip()

BRAIN_URL = os.getenv("BRAIN_URL", "https://brainbot-4wcm.onrender.com/api/crypto/webhook").strip()
BRAIN_TOKEN = (
    os.getenv("BRAIN_TOKEN", "").strip()
    or os.getenv("ORCHESTRATOR_SECRET", "").strip()
    or os.getenv("API_SECRET", "").strip()
)

BOT_COPY_SYNC_URL = os.getenv("BOT_COPY_SYNC_URL", "").strip()
DASHBOARD_TOKEN = os.getenv("DASHBOARD_TOKEN", "").strip()

OUTPUT_FILE = os.getenv("BEST_TRADER_FILE", "best_trader.json").strip()

MIN_ACCOUNT_VALUE = float(os.getenv("SCAN_MIN_ACCOUNT_USD", "5000"))
MAX_ACCOUNT_VALUE = float(os.getenv("SCAN_MAX_ACCOUNT_USD", "10000000"))
MAX_TRADES_PER_DAY = float(os.getenv("SCAN_MAX_TRADES_PER_DAY", "45"))
MAX_LEVERAGE = float(os.getenv("SCAN_MAX_LEVERAGE", "15"))
MIN_WIN_RATE = float(os.getenv("SCAN_MIN_WIN_RATE", "0.50"))
MIN_WEEK_PNL = float(os.getenv("SCAN_MIN_WEEK_PNL", "200"))
MIN_MONTH_PNL = float(os.getenv("SCAN_MIN_MONTH_PNL", "1000"))
MIN_MONTH_ROI = float(os.getenv("SCAN_MIN_MONTH_ROI", "0.05"))
TOP_CANDIDATES = int(os.getenv("SCAN_TOP_CANDIDATES", "120"))


def is_gold_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    return any(k in c for k in ("GOLD", "XAU", "PAXG", "XAUT"))


def is_btc_coin(coin: str) -> bool:
    c = str(coin or "").upper()
    base = c.split(":")[-1].split("/")[0].split("-")[0]
    return base == "BTC" or base == "WBTC"


def hl_info(payload: dict, retries: int = 3):
    delay = 1.5
    for attempt in range(retries):
        try:
            resp = requests.post(HL_INFO_URL, json=payload, timeout=15)
            if resp.status_code == 429 and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2.0
                continue
            resp.raise_for_status()
            return resp.json()
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2.0
    return {}


def fetch_leaderboard() -> list:
    resp = requests.get(HL_LEADERBOARD_URL, timeout=25)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        return data.get("leaderboardRows") or []
    if isinstance(data, list):
        return data
    return []


def extract_window_metrics(row: dict) -> dict:
    perfs = {}
    for item in row.get("windowPerformances") or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            perfs[str(item[0]).lower()] = item[1] or {}
        elif isinstance(item, dict) and "window" in item:
            perfs[str(item["window"]).lower()] = item

    week = perfs.get("week") or {}
    month = perfs.get("month") or {}

    return {
        "week_pnl": float(week.get("pnl") or 0.0),
        "week_roi": float(week.get("roi") or 0.0),
        "month_pnl": float(month.get("pnl") or 0.0),
        "month_roi": float(month.get("roi") or 0.0),
    }


def _score_fills_subset(fills_subset: list, account_value: float, current_leverage: float, metrics: dict, address: str, asset_tag: str, open_pos_list: list) -> dict | None:
    if len(fills_subset) < 5:
        return None

    timestamps = [int(f["time"]) for f in fills_subset if f.get("time")]
    if len(timestamps) < 2:
        return None

    # Vérifier que le trader a tradé cet actif récemment (moins de 14 jours)
    age_days = (time.time() * 1000.0 - max(timestamps)) / (1000.0 * 86400.0)
    if age_days > 14.0:
        return None

    span_days = max((max(timestamps) - min(timestamps)) / (1000.0 * 86400.0), 1.0)
    trades_per_day = len(fills_subset) / span_days
    if trades_per_day > MAX_TRADES_PER_DAY:
        return None

    closed_pnls = [float(f.get("closedPnl") or 0.0) for f in fills_subset if float(f.get("closedPnl") or 0.0) != 0.0]
    if len(closed_pnls) < 4:
        return None

    asset_net_pnl = sum(closed_pnls)
    if asset_net_pnl <= 0:
        return None

    wins = [p for p in closed_pnls if p > 0]
    losses = [abs(p) for p in closed_pnls if p < 0]
    win_rate = len(wins) / len(closed_pnls)
    if win_rate < MIN_WIN_RATE:
        return None

    profit_factor = sum(wins) / (sum(losses) if losses else 1.0)
    roi_month = float(metrics.get("month_roi") or 0.0)

    # Bonus si une position est déjà ouverte sur cet actif
    active_bonus = 15.0 if len(open_pos_list) > 0 else 0.0

    score = (
        (roi_month * 100.0) * 0.25
        + (win_rate * 100.0) * 0.35
        + (min(profit_factor, 5.0) * 15.0) * 0.25
        + min(asset_net_pnl / max(account_value, 1.0) * 100.0, 100.0) * 0.15
        + active_bonus
        - (trades_per_day * 0.4)
    )

    return {
        "address": address,
        "specialty": asset_tag,
        "account_value": round(account_value, 2),
        "asset_closed_pnl": round(asset_net_pnl, 2),
        "asset_fills_count": len(fills_subset),
        "pnl_week": round(float(metrics.get("week_pnl") or 0.0), 2),
        "pnl_month": round(float(metrics.get("month_pnl") or 0.0), 2),
        "roi_month_pct": round(roi_month * 100.0, 2),
        "win_rate_pct": round(win_rate * 100.0, 2),
        "profit_factor": round(profit_factor, 2),
        "trades_per_day": round(trades_per_day, 1),
        "current_leverage": round(current_leverage, 2),
        "open_positions": open_pos_list,
        "open_positions_count": len(open_pos_list),
        "score": round(score, 2),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def analyze_wallet_for_gold_and_btc(address: str, metrics: dict) -> tuple[dict | None, dict | None]:
    try:
        state = hl_info({"type": "clearinghouseState", "user": address})
        if not isinstance(state, dict):
            return None, None

        margin = state.get("marginSummary") or {}
        account_value = float(margin.get("accountValue") or 0.0)
        total_ntl_pos = float(margin.get("totalNtlPos") or 0.0)

        if not (MIN_ACCOUNT_VALUE <= account_value <= MAX_ACCOUNT_VALUE):
            return None, None

        current_leverage = (total_ntl_pos / account_value) if account_value > 0 else 0.0
        if current_leverage > MAX_LEVERAGE:
            return None, None

        open_gold = []
        open_btc = []
        for ap in state.get("assetPositions") or []:
            pos = (ap or {}).get("position") or {}
            coin = str(pos.get("coin") or "")
            szi = float(pos.get("szi") or 0.0)
            if szi == 0.0:
                continue
            item = {
                "coin": coin,
                "side": "long" if szi > 0 else "short",
                "size": szi,
                "entry_px": float(pos.get("entryPx") or 0.0),
            }
            if is_gold_coin(coin):
                open_gold.append(item)
            elif is_btc_coin(coin):
                open_btc.append(item)

        fills = hl_info({"type": "userFills", "user": address})
        if not isinstance(fills, list) or len(fills) < 5:
            return None, None

        gold_fills = [f for f in fills if isinstance(f, dict) and is_gold_coin(f.get("coin", ""))]
        btc_fills = [f for f in fills if isinstance(f, dict) and is_btc_coin(f.get("coin", ""))]

        gold_profile = _score_fills_subset(gold_fills, account_value, current_leverage, metrics, address, "GOLD", open_gold)
        btc_profile = _score_fills_subset(btc_fills, account_value, current_leverage, metrics, address, "BTC", open_btc)

        return gold_profile, btc_profile
    except Exception as e:
        print(f"[SCAN WARN] {address[:10]}...: {e}", flush=True)
        return None, None


def run_scanner(top_n_candidates: int = TOP_CANDIDATES) -> dict:
    rows = fetch_leaderboard()
    candidates = []

    for row in rows:
        if not isinstance(row, dict):
            continue
        addr = (row.get("ethAddress") or "").strip()
        if not addr:
            continue
        m = extract_window_metrics(row)
        if (
            m["week_pnl"] >= MIN_WEEK_PNL
            and m["month_pnl"] >= MIN_MONTH_PNL
            and m["month_roi"] >= MIN_MONTH_ROI
        ):
            candidates.append({"address": addr, **m})

    candidates.sort(key=lambda x: x["month_pnl"], reverse=True)
    candidates = candidates[:top_n_candidates]

    gold_traders = []
    btc_traders = []

    for c in candidates:
        g_prof, b_prof = analyze_wallet_for_gold_and_btc(c["address"], c)
        if g_prof:
            gold_traders.append(g_prof)
        if b_prof:
            btc_traders.append(b_prof)
        time.sleep(0.25)

    gold_traders.sort(key=lambda x: x["score"], reverse=True)
    btc_traders.sort(key=lambda x: x["score"], reverse=True)

    return {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "best_gold": gold_traders[0] if gold_traders else None,
        "best_btc": btc_traders[0] if btc_traders else None,
        "top_gold": gold_traders[:5],
        "top_btc": btc_traders[:5],
    }


def push_to_brainbot(result: dict):
    if not BRAIN_URL:
        return
    headers = {"Content-Type": "application/json"}
    if BRAIN_TOKEN:
        headers["Authorization"] = f"Bearer {BRAIN_TOKEN}"
        headers["X-Brain-Token"] = BRAIN_TOKEN

    payload = {
        "type": "copy_scanner",
        "source": "hyper_scanner.py",
        "timestamp_utc": result.get("updated_at_utc"),
        "best_gold": result.get("best_gold"),
        "best_btc": result.get("best_btc"),
        "top_gold": result.get("top_gold", []),
        "top_btc": result.get("top_btc", []),
    }
    try:
        resp = requests.post(BRAIN_URL, json=payload, headers=headers, timeout=10)
        print(f"[BRAIN] Rapport GOLD/BTC envoyé -> HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"[BRAIN WARN] {e}", flush=True)


def push_target_to_bot(result: dict):
    if not BOT_COPY_SYNC_URL:
        return
    headers = {"Content-Type": "application/json"}
    tok = DASHBOARD_TOKEN or BRAIN_TOKEN
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Dashboard-Token"] = tok
    try:
        resp = requests.post(
            BOT_COPY_SYNC_URL,
            json=result,
            headers=headers,
            timeout=10,
        )
        print(f"[BOT SYNC] Cibles GOLD/BTC transmises -> HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"[BOT SYNC WARN] {e}", flush=True)


def main():
    print("Démarrage du scan on-chain Hyperliquid (spécialistes GOLD & BTC)...", flush=True)
    result = run_scanner()

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print("Meilleur trader GOLD (semaine) :", json.dumps(result.get("best_gold"), indent=2, ensure_ascii=False), flush=True)
    print("Meilleur trader BTC (week-end) :", json.dumps(result.get("best_btc"), indent=2, ensure_ascii=False), flush=True)
    push_to_brainbot(result)
    push_target_to_bot(result)


if __name__ == "__main__":
    main()
