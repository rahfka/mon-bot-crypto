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

# Plancher de compte abaissé à 1 000 $ : le scan du 2026-12-16 a rejeté 110
# candidats en compte_hors_plage — le classement par ROI ramène de petits
# comptes, et un scalper or sur 2 000 $ reste copiable (sizing proportionnel).
MIN_ACCOUNT_VALUE = float(os.getenv("SCAN_MIN_ACCOUNT_USD", "1000"))
# Pas de plafond de taille de compte par défaut : le diagnostic du 2026-12-15
# a montré que le plafond de 10 M$ rejetait 42 des 120 candidats (les plus
# gros PnL du leaderboard sont des comptes énormes). La pertinence d'un trader
# est jugée par la spécialité et les métriques par trade, pas par sa taille ;
# le sizing de copie est proportionnel. SCAN_MAX_ACCOUNT_USD > 0 réactive un plafond.
MAX_ACCOUNT_VALUE = float(os.getenv("SCAN_MAX_ACCOUNT_USD", "0"))
MAX_TRADES_PER_DAY = float(os.getenv("SCAN_MAX_TRADES_PER_DAY", "45"))
MAX_LEVERAGE = float(os.getenv("SCAN_MAX_LEVERAGE", "15"))
MIN_WIN_RATE = float(os.getenv("SCAN_MIN_WIN_RATE", "0.50"))
# Planchers PnL abaissés : en valeur absolue, ils excluaient les petits
# scalpers spécialisés (un compte de 20 k$ qui gagne 800 $/mois est excellent
# mais passait sous les 1 000 $). Le ROI mensuel reste le garde-fou qualité.
MIN_WEEK_PNL = float(os.getenv("SCAN_MIN_WEEK_PNL", "25"))
MIN_MONTH_PNL = float(os.getenv("SCAN_MIN_MONTH_PNL", "100"))
MIN_MONTH_ROI = float(os.getenv("SCAN_MIN_MONTH_ROI", "0.05"))
# 400 candidats : le scan du 2026-12-16 n'a trouvé aucun candidat or avec
# 20 trades complets parmi 250 ; l'entonnoir doit aller plus loin dans le
# classement ROI avant de conclure qu'il n'y a pas de scalper or.
TOP_CANDIDATES = int(os.getenv("SCAN_TOP_CANDIDATES", "400"))

# Critères « vrai scalper » : trades complets reconstruits depuis les fills,
# jamais de métriques par fill.
# Fenêtre de 60 jours : laisse aux spécialistes or moins fréquents le temps
# d'accumuler 20 trades complets (la fréquence est calculée sur l'étendue
# réelle des trades, pas sur la fenêtre, donc pas de dilution).
WINDOW_DAYS = float(os.getenv("SCAN_WINDOW_DAYS", "60"))
MIN_COMPLETED_TRADES = int(os.getenv("SCAN_MIN_COMPLETED_TRADES", "20"))
NEAR_MISS_MIN_TRADES = int(os.getenv("SCAN_NEAR_MISS_MIN_TRADES", "10"))
MAX_MEDIAN_HOLD_HOURS = float(os.getenv("SCAN_MAX_MEDIAN_HOLD_HOURS", "12"))
MIN_TRADES_PER_DAY = float(os.getenv("SCAN_MIN_TRADES_PER_DAY", "0.5"))
MAX_DRAWDOWN_PCT = float(os.getenv("SCAN_MAX_DRAWDOWN_PCT", "25"))
MIN_ASSET_SHARE = float(os.getenv("SCAN_MIN_ASSET_SHARE", "0.30"))
MAX_LAST_TRADE_AGE_DAYS = float(os.getenv("SCAN_MAX_LAST_TRADE_AGE_DAYS", "7"))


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


def _fill_delta(fill: dict) -> float:
    """Variation signée de position d'un fill (achat +, vente −)."""
    try:
        sz = float(fill.get("sz") or 0.0)
    except Exception:
        return 0.0
    side = str(fill.get("side") or "").upper()
    if side == "B":
        return sz
    if side == "A":
        return -sz
    direction = str(fill.get("dir") or "").lower()
    if "buy" in direction or "long" in direction:
        return sz
    if "sell" in direction or "short" in direction:
        return -sz
    return 0.0


def reconstruct_trades(fills: list) -> list:
    """Reconstruit les trades complets (position 0 → 0) depuis les fills.

    Chaque trade : PnL net (closedPnl − frais), durée, notionnel moyen.
    Un retournement (passage par zéro) ferme le trade et en ouvre un autre.
    Le premier trade peut être tronqué si la fenêtre commence en pleine
    position : il est écarté (incomplet) sauf s'il part de zéro.
    """
    ordered = sorted(
        [f for f in fills if isinstance(f, dict) and f.get("time")],
        key=lambda f: int(f["time"]),
    )
    trades = []
    position = 0.0
    current = None

    def _start(ts):
        return {"open_ts": ts, "pnl": 0.0, "fees": 0.0, "notional_sum": 0.0, "fills": 0, "from_zero": True}

    for f in ordered:
        ts = int(f["time"])
        delta = _fill_delta(f)
        if delta == 0.0:
            continue
        try:
            closed_pnl = float(f.get("closedPnl") or 0.0)
        except Exception:
            closed_pnl = 0.0
        try:
            fee = float(f.get("fee") or 0.0)
        except Exception:
            fee = 0.0
        try:
            notional = abs(float(f.get("px") or 0.0) * float(f.get("sz") or 0.0))
        except Exception:
            notional = 0.0

        if current is None:
            current = _start(ts)
            current["from_zero"] = abs(position) < 1e-12

        new_position = position + delta
        crossed = (position > 0 and new_position < 0) or (position < 0 and new_position > 0)
        current["pnl"] += closed_pnl
        current["fees"] += fee
        current["notional_sum"] += notional
        current["fills"] += 1

        if abs(new_position) < 1e-12 or crossed:
            if current["from_zero"]:
                trades.append({
                    "open_ts": current["open_ts"],
                    "close_ts": ts,
                    "net_pnl": current["pnl"] - current["fees"],
                    "gross_pnl": current["pnl"],
                    "fees": current["fees"],
                    "duration_hours": max((ts - current["open_ts"]) / 3600000.0, 0.0),
                    "fills": current["fills"],
                })
            position = new_position
            current = _start(ts) if crossed else None
            if current is not None:
                current["from_zero"] = True
        else:
            position = new_position

    return trades


def _median(values: list) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    mid = len(s) // 2
    if len(s) % 2:
        return float(s[mid])
    return (float(s[mid - 1]) + float(s[mid])) / 2.0


def compute_trade_metrics(trades: list, account_value: float, span_days: float) -> dict:
    """Métriques honnêtes sur trades complets (jamais par fill)."""
    pnls = [t["net_pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [abs(p) for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = sum(losses)
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (5.0 if gross_win > 0 else 0.0)

    cumulative = 0.0
    peak = 0.0
    max_dd_usd = 0.0
    for t in sorted(trades, key=lambda x: x["close_ts"]):
        cumulative += t["net_pnl"]
        peak = max(peak, cumulative)
        max_dd_usd = max(max_dd_usd, peak - cumulative)
    max_dd_pct = (max_dd_usd / account_value * 100.0) if account_value > 0 else 0.0

    active_days = len({datetime.fromtimestamp(t["close_ts"] / 1000.0, tz=timezone.utc).date() for t in trades})
    return {
        "completed_trades": len(trades),
        "net_pnl": sum(pnls),
        "win_rate": (len(wins) / len(pnls)) if pnls else 0.0,
        "profit_factor": profit_factor,
        "expectancy_usd": (sum(pnls) / len(pnls)) if pnls else 0.0,
        "median_hold_hours": _median([t["duration_hours"] for t in trades]),
        "trades_per_day": (len(trades) / span_days) if span_days > 0 else 0.0,
        "max_drawdown_pct": max_dd_pct,
        "active_days_ratio": (active_days / span_days) if span_days > 0 else 0.0,
        "losing_trades": len(losses),
    }


def _evaluate_fills_subset(fills_subset: list, account_value: float, current_leverage: float, metrics: dict, address: str, asset_tag: str, open_pos_list: list, total_net_pnl_all: float = 0.0) -> dict:
    """Évalue un sous-ensemble de fills : profil qualifié ou raisons d'échec.

    Retourne {"profile": dict|None, "failures": [codes], "metrics": {...}}.
    Les codes d'échec servent au diagnostic des seuils (voir run_scanner) :
    sans eux, un scan sans qualifié ne dit pas quel critère bloque.
    """
    diag: dict = {"profile": None, "failures": [], "metrics": {}, "address": address, "asset": asset_tag}
    trades = reconstruct_trades(fills_subset)
    diag["metrics"]["completed_trades"] = len(trades)
    if len(trades) < MIN_COMPLETED_TRADES:
        diag["failures"].append("trades_insuffisants")
        return diag

    now_ms = time.time() * 1000.0
    last_close = max(t["close_ts"] for t in trades)
    last_age_days = (now_ms - last_close) / 86400000.0
    diag["metrics"]["last_trade_age_days"] = round(last_age_days, 2)

    span_days = max((max(t["close_ts"] for t in trades) - min(t["open_ts"] for t in trades)) / 86400000.0, 1.0)
    m = compute_trade_metrics(trades, account_value, span_days)

    asset_share = 1.0
    if total_net_pnl_all > 0:
        asset_share = m["net_pnl"] / total_net_pnl_all

    diag["metrics"].update({
        "net_pnl": round(m["net_pnl"], 2),
        "win_rate_pct": round(m["win_rate"] * 100.0, 2),
        "median_hold_hours": round(m["median_hold_hours"], 2),
        "trades_per_day": round(m["trades_per_day"], 2),
        "expectancy_usd": round(m["expectancy_usd"], 2),
        "max_drawdown_pct": round(m["max_drawdown_pct"], 2),
        "asset_pnl_share_pct": round(asset_share * 100.0, 1),
    })

    if last_age_days > MAX_LAST_TRADE_AGE_DAYS:
        diag["failures"].append("dernier_trade_trop_ancien")
    if m["net_pnl"] <= 0 or m["expectancy_usd"] <= 0:
        diag["failures"].append("pnl_net_negatif")
    if m["win_rate"] < MIN_WIN_RATE:
        diag["failures"].append("win_rate_bas")
    if m["median_hold_hours"] > MAX_MEDIAN_HOLD_HOURS:
        diag["failures"].append("duree_mediane_longue")
    if not (MIN_TRADES_PER_DAY <= m["trades_per_day"] <= MAX_TRADES_PER_DAY):
        diag["failures"].append("frequence_hors_plage")
    if m["max_drawdown_pct"] > MAX_DRAWDOWN_PCT:
        diag["failures"].append("drawdown_eleve")
    if total_net_pnl_all > 0 and asset_share < MIN_ASSET_SHARE:
        diag["failures"].append("specialite_faible")
    if diag["failures"]:
        return diag

    roi_month = float(metrics.get("month_roi") or 0.0)
    score = (
        min(m["profit_factor"], 5.0) * 12.0
        + m["win_rate"] * 30.0
        + min(m["expectancy_usd"] / max(account_value, 1.0) * 1000.0, 20.0)
        + m["active_days_ratio"] * 15.0
        + asset_share * 10.0
        - m["max_drawdown_pct"] * 0.5
        - min(m["median_hold_hours"], 24.0) * 0.3
    )

    diag["profile"] = {
        "address": address,
        "specialty": asset_tag,
        "account_value": round(account_value, 2),
        "asset_closed_pnl": round(m["net_pnl"], 2),
        "asset_fills_count": len(fills_subset),
        "completed_trades": m["completed_trades"],
        "median_hold_hours": round(m["median_hold_hours"], 2),
        "expectancy_usd": round(m["expectancy_usd"], 2),
        "max_drawdown_pct": round(m["max_drawdown_pct"], 2),
        "asset_pnl_share_pct": round(asset_share * 100.0, 1),
        "qualified": True,
        "pnl_week": round(float(metrics.get("week_pnl") or 0.0), 2),
        "pnl_month": round(float(metrics.get("month_pnl") or 0.0), 2),
        "roi_month_pct": round(roi_month * 100.0, 2),
        "win_rate_pct": round(m["win_rate"] * 100.0, 2),
        "profit_factor": round(m["profit_factor"], 2),
        "trades_per_day": round(m["trades_per_day"], 2),
        "current_leverage": round(current_leverage, 2),
        "open_positions": open_pos_list,
        "open_positions_count": len(open_pos_list),
        "score": round(score, 2),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    return diag


def _score_fills_subset(fills_subset: list, account_value: float, current_leverage: float, metrics: dict, address: str, asset_tag: str, open_pos_list: list, total_net_pnl_all: float = 0.0) -> dict | None:
    """Profil qualifié ou None (compatibilité ; le diagnostic vit dans _evaluate_fills_subset)."""
    return _evaluate_fills_subset(
        fills_subset, account_value, current_leverage, metrics, address, asset_tag, open_pos_list, total_net_pnl_all
    )["profile"]


def _near_misses(evals: list, limit: int = 3) -> list:
    """Candidats proches de la qualification : métriques calculées, ≤ 2 échecs.

    Sert à calibrer les seuils avec des données plutôt qu'au hasard : si les
    meilleurs near-miss échouent tous sur le même critère, c'est ce seuil-là
    qu'il faut discuter.
    """
    # Seuil near-miss abaissé à 10 trades : un candidat à 12 trades complets
    # bloqué uniquement par trades_insuffisants doit être visible pour
    # décider si le minimum de 20 est le bon curseur.
    pool = [
        e for e in evals
        if e.get("profile") is None
        and 1 <= len(e.get("failures") or []) <= 2
        and (e.get("metrics") or {}).get("completed_trades", 0) >= NEAR_MISS_MIN_TRADES
    ]
    pool.sort(key=lambda e: (len(e["failures"]), -float((e.get("metrics") or {}).get("expectancy_usd") or 0.0)))
    return [
        {"address": e["address"], "asset": e["asset"], "failures": e["failures"], "metrics": e["metrics"]}
        for e in pool[:limit]
    ]


def _failure_counts(evals: list) -> dict:
    counts: dict = {}
    for e in evals:
        for code in e.get("failures") or []:
            counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _wallet_failure(address: str, code: str) -> tuple[dict, dict]:
    base = {"profile": None, "failures": [code], "metrics": {}, "address": address}
    return ({**base, "asset": "GOLD"}, {**base, "asset": "BTC"})


def analyze_wallet_for_gold_and_btc(address: str, metrics: dict) -> tuple[dict, dict]:
    """Retourne (éval GOLD, éval BTC) : profil ou raisons d'échec, par actif."""
    try:
        state = hl_info({"type": "clearinghouseState", "user": address})
        if not isinstance(state, dict):
            return _wallet_failure(address, "etat_indisponible")

        margin = state.get("marginSummary") or {}
        account_value = float(margin.get("accountValue") or 0.0)
        total_ntl_pos = float(margin.get("totalNtlPos") or 0.0)

        if account_value < MIN_ACCOUNT_VALUE or (MAX_ACCOUNT_VALUE > 0 and account_value > MAX_ACCOUNT_VALUE):
            return _wallet_failure(address, "compte_hors_plage")

        current_leverage = (total_ntl_pos / account_value) if account_value > 0 else 0.0
        if current_leverage > MAX_LEVERAGE:
            return _wallet_failure(address, "levier_eleve")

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

        start_ms = int((time.time() - WINDOW_DAYS * 86400.0) * 1000.0)
        fills = hl_info({"type": "userFillsByTime", "user": address, "startTime": start_ms})
        if not isinstance(fills, list) or len(fills) < 5:
            return _wallet_failure(address, "fills_insuffisants")

        gold_fills = [f for f in fills if isinstance(f, dict) and is_gold_coin(f.get("coin", ""))]
        btc_fills = [f for f in fills if isinstance(f, dict) and is_btc_coin(f.get("coin", ""))]

        # PnL net total (tous actifs) sur la fenêtre, pour la part de spécialité.
        total_net_pnl_all = 0.0
        for f in fills:
            if not isinstance(f, dict):
                continue
            try:
                total_net_pnl_all += float(f.get("closedPnl") or 0.0) - float(f.get("fee") or 0.0)
            except Exception:
                continue

        gold_eval = _evaluate_fills_subset(gold_fills, account_value, current_leverage, metrics, address, "GOLD", open_gold, total_net_pnl_all)
        btc_eval = _evaluate_fills_subset(btc_fills, account_value, current_leverage, metrics, address, "BTC", open_btc, total_net_pnl_all)

        return gold_eval, btc_eval
    except Exception as e:
        print(f"[SCAN WARN] {address[:10]}...: {e}", flush=True)
        return _wallet_failure(address, "erreur_api")


def _select_candidates(candidates: list, top_n: int) -> list:
    """Union de deux classements : PnL mensuel absolu et ROI mensuel.

    Un classement par PnL absolu seul ne retient que des baleines
    multi-actifs ; les scalpers spécialisés (petits comptes, ROI élevé)
    n'entrent jamais dans l'entonnoir. Diagnostic du 2026-12-15 : sur les
    120 candidats par PnL, 73 avaient moins de 20 trades or complets et 42
    étaient rejetés par le plafond de taille de compte — aucun n'atteignait
    les critères de qualification.
    """
    by_pnl = sorted(candidates, key=lambda x: x["month_pnl"], reverse=True)
    by_roi = sorted(candidates, key=lambda x: x["month_roi"], reverse=True)
    half = max(top_n // 2, 1)
    seen: set = set()
    selected: list = []
    for cand in by_pnl[:half] + by_roi[:half] + by_pnl[half:] + by_roi[half:]:
        if cand["address"] in seen:
            continue
        seen.add(cand["address"])
        selected.append(cand)
        if len(selected) >= top_n:
            break
    return selected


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

    prefiltered = len(candidates)
    candidates = _select_candidates(candidates, top_n_candidates)

    print(
        f"[SCAN DIAG] Leaderboard: {len(rows)} lignes, {prefiltered} après pré-filtre "
        f"(semaine ≥ {MIN_WEEK_PNL:.0f} $, mois ≥ {MIN_MONTH_PNL:.0f} $, ROI mois ≥ {MIN_MONTH_ROI * 100:.0f} %), "
        f"{len(candidates)} analysés.",
        flush=True,
    )

    gold_traders = []
    btc_traders = []
    gold_evals = []
    btc_evals = []

    for c in candidates:
        g_eval, b_eval = analyze_wallet_for_gold_and_btc(c["address"], c)
        gold_evals.append(g_eval)
        btc_evals.append(b_eval)
        if g_eval.get("profile"):
            gold_traders.append(g_eval["profile"])
        if b_eval.get("profile"):
            btc_traders.append(b_eval["profile"])
        time.sleep(0.4)

    gold_traders.sort(key=lambda x: x["score"], reverse=True)
    btc_traders.sort(key=lambda x: x["score"], reverse=True)

    near_gold = _near_misses(gold_evals)
    near_btc = _near_misses(btc_evals)
    for asset, evals, qualified, near in (
        ("GOLD", gold_evals, gold_traders, near_gold),
        ("BTC", btc_evals, btc_traders, near_btc),
    ):
        print(
            f"[SCAN DIAG] {asset}: {len(evals)} évalués, {len(qualified)} qualifiés; "
            f"échecs par critère: {_failure_counts(evals)}",
            flush=True,
        )
        for nm in near:
            print(
                f"[SCAN DIAG] {asset} near-miss {nm['address'][:10]}... échecs={nm['failures']} métriques={nm['metrics']}",
                flush=True,
            )

    return {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "best_gold": gold_traders[0] if gold_traders else None,
        "best_btc": btc_traders[0] if btc_traders else None,
        "top_gold": gold_traders[:5],
        "top_btc": btc_traders[:5],
        "near_miss_gold": near_gold,
        "near_miss_btc": near_btc,
        "scan_diagnostics": {
            "leaderboard_rows": len(rows),
            "after_prefilter": prefiltered,
            "analyzed": len(candidates),
            "gold_failures": _failure_counts(gold_evals),
            "btc_failures": _failure_counts(btc_evals),
        },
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


def _preserve_previous_targets(result: dict) -> dict:
    """Si aucun trader qualifié n'est trouvé, conserve les cibles précédentes.

    Évite de laisser le bot sans cible (ou de changer de trader) sur un scan
    vide ; les anciennes cibles sont marquées "stale" pour traçabilité.
    """
    if result.get("best_gold") and result.get("best_btc"):
        return result
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            previous = json.load(f)
    except Exception:
        return result
    for key in ("best_gold", "best_btc"):
        if not result.get(key) and previous.get(key):
            kept = dict(previous[key])
            kept["stale"] = True
            result[key] = kept
            print(f"[SCAN] Aucun trader {key} qualifié : cible précédente conservée ({kept.get('address', '')[:10]}...)", flush=True)
    return result


def main():
    print("Démarrage du scan on-chain Hyperliquid (spécialistes GOLD & BTC)...", flush=True)
    result = _preserve_previous_targets(run_scanner())

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print("Meilleur trader GOLD (semaine) :", json.dumps(result.get("best_gold"), indent=2, ensure_ascii=False), flush=True)
    print("Meilleur trader BTC (week-end) :", json.dumps(result.get("best_btc"), indent=2, ensure_ascii=False), flush=True)
    push_to_brainbot(result)
    push_target_to_bot(result)


if __name__ == "__main__":
    main()
