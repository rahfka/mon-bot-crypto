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

MIN_ACCOUNT_VALUE = float(os.getenv("SCAN_MIN_ACCOUNT_USD", "10000"))
MAX_ACCOUNT_VALUE = float(os.getenv("SCAN_MAX_ACCOUNT_USD", "5000000"))
MAX_TRADES_PER_DAY = float(os.getenv("SCAN_MAX_TRADES_PER_DAY", "40"))
MAX_LEVERAGE = float(os.getenv("SCAN_MAX_LEVERAGE", "12"))
MIN_WIN_RATE = float(os.getenv("SCAN_MIN_WIN_RATE", "0.52"))
MIN_WEEK_PNL = float(os.getenv("SCAN_MIN_WEEK_PNL", "500"))
MIN_MONTH_PNL = float(os.getenv("SCAN_MIN_MONTH_PNL", "2000"))
MIN_MONTH_ROI = float(os.getenv("SCAN_MIN_MONTH_ROI", "0.10"))
TOP_CANDIDATES = int(os.getenv("SCAN_TOP_CANDIDATES", "80"))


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
    all_time = perfs.get("alltime") or {}

    return {
        "week_pnl": float(week.get("pnl") or 0.0),
        "week_roi": float(week.get("roi") or 0.0),
        "month_pnl": float(month.get("pnl") or 0.0),
        "month_roi": float(month.get("roi") or 0.0),
        "alltime_pnl": float(all_time.get("pnl") or 0.0),
    }


def analyze_wallet(address: str, metrics: dict) -> dict | None:
    try:
        state = hl_info({"type": "clearinghouseState", "user": address})
        if not isinstance(state, dict):
            return None

        margin = state.get("marginSummary") or {}
        account_value = float(margin.get("accountValue") or 0.0)
        total_ntl_pos = float(margin.get("totalNtlPos") or 0.0)

        if not (MIN_ACCOUNT_VALUE <= account_value <= MAX_ACCOUNT_VALUE):
            return None

        current_leverage = (total_ntl_pos / account_value) if account_value > 0 else 0.0
        if current_leverage > MAX_LEVERAGE:
            return None

        fills = hl_info({"type": "userFills", "user": address})
        if not isinstance(fills, list) or len(fills) < 15:
            return None

        timestamps = [int(f["time"]) for f in fills if isinstance(f, dict) and f.get("time")]
        if len(timestamps) < 2:
            return None

        span_days = max((max(timestamps) - min(timestamps)) / (1000.0 * 86400.0), 1.0)
        trades_per_day = len(fills) / span_days
        if trades_per_day > MAX_TRADES_PER_DAY:
            return None

        closed_pnls = []
        for f in fills:
            if not isinstance(f, dict):
                continue
            cp = float(f.get("closedPnl") or 0.0)
            if cp != 0.0:
                closed_pnls.append(cp)

        if len(closed_pnls) < 10:
            return None

        wins = [p for p in closed_pnls if p > 0]
        losses = [abs(p) for p in closed_pnls if p < 0]
        win_rate = len(wins) / len(closed_pnls)

        if win_rate < MIN_WIN_RATE:
            return None

        gross_profit = sum(wins)
        gross_loss = sum(losses) if losses else 1.0
        profit_factor = gross_profit / gross_loss

        roi_month = float(metrics.get("month_roi") or 0.0)
        pnl_month = float(metrics.get("month_pnl") or 0.0)
        pnl_week = float(metrics.get("week_pnl") or 0.0)

        score = (
            (roi_month * 100.0) * 0.35
            + (win_rate * 100.0) * 0.30
            + (min(profit_factor, 5.0) * 15.0) * 0.25
            - (trades_per_day * 0.5) * 0.10
        )

        open_positions = []
        for ap in state.get("assetPositions") or []:
            pos = (ap or {}).get("position") or {}
            coin = pos.get("coin")
            szi = float(pos.get("szi") or 0.0)
            if coin and szi != 0.0:
                open_positions.append({
                    "coin": coin,
                    "side": "long" if szi > 0 else "short",
                    "size": szi,
                    "entry_px": float(pos.get("entryPx") or 0.0),
                })

        return {
            "address": address,
            "account_value": round(account_value, 2),
            "pnl_week": round(pnl_week, 2),
            "pnl_month": round(pnl_month, 2),
            "roi_month_pct": round(roi_month * 100.0, 2),
            "win_rate_pct": round(win_rate * 100.0, 2),
            "profit_factor": round(profit_factor, 2),
            "trades_per_day": round(trades_per_day, 1),
            "current_leverage": round(current_leverage, 2),
            "score": round(score, 2),
            "open_positions_count": len(open_positions),
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        print(f"[SCAN WARN] {address[:10]}...: {e}", flush=True)
        return None


def run_scanner(top_n_candidates: int = TOP_CANDIDATES) -> list:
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

    candidates.sort(key=lambda x: x["month_roi"], reverse=True)
    candidates = candidates[:top_n_candidates]

    scored = []
    for c in candidates:
        res = analyze_wallet(c["address"], c)
        if res:
            scored.append(res)
        time.sleep(0.25)

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


def push_to_brainbot(ranked: list):
    if not BRAIN_URL or not ranked:
        return
    headers = {"Content-Type": "application/json"}
    if BRAIN_TOKEN:
        headers["Authorization"] = f"Bearer {BRAIN_TOKEN}"
        headers["X-Brain-Token"] = BRAIN_TOKEN

    payload = {
        "type": "copy_scanner",
        "source": "hyper_scanner.py",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "top_trader": ranked[0],
        "top_5": ranked[:5],
    }
    try:
        resp = requests.post(BRAIN_URL, json=payload, headers=headers, timeout=10)
        print(f"[BRAIN] Rapport scanner envoyé -> HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"[BRAIN WARN] {e}", flush=True)


def push_target_to_bot(top_trader: dict):
    if not BOT_COPY_SYNC_URL or not top_trader:
        return
    headers = {"Content-Type": "application/json"}
    tok = DASHBOARD_TOKEN or BRAIN_TOKEN
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Dashboard-Token"] = tok
    try:
        resp = requests.post(
            BOT_COPY_SYNC_URL,
            json={"target_trader": top_trader},
            headers=headers,
            timeout=10,
        )
        print(f"[BOT SYNC] Cible transmise -> HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"[BOT SYNC WARN] {e}", flush=True)


def main():
    print("Démarrage du scan on-chain Hyperliquid...", flush=True)
    ranked = run_scanner()
    top_5 = ranked[:5]

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(top_5, f, indent=2, ensure_ascii=False)

    if top_5:
        print("Meilleur trader sélectionné :", json.dumps(top_5[0], indent=2, ensure_ascii=False), flush=True)
        push_to_brainbot(top_5)
        push_target_to_bot(top_5[0])
    else:
        print("Aucun wallet n'a passé tous les filtres stricts sur ce cycle.", flush=True)


if __name__ == "__main__":
    main()
