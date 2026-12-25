import hmac
import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass

import ccxt
import numpy as np
import pandas as pd
import requests
from flask import Flask, Response, jsonify, render_template_string, request

from copy_engine import (
    compute_copy_targets,
    compute_risk_notional,
    entry_deviation_pct,
    exit_confirmation_step,
    is_btc_coin,
    is_gold_coin,
    load_target_trader_for_asset,
    normalize_coin,
    trader_holds_same_side,
)
from pro_scalping import (
    compute_r_multiple,
    evaluate_pro_signal,
    exit_reason_for,
    exit_reason_from_fill,
    rearm_on_stop,
    rearm_update,
    trailing_sl_price,
    pro_schedule_block,
    pro_tp_price,
)
import shadow_momentum
import us_open_oco
import preopen_bias_shadow

app = Flask(__name__)

# --- CONFIGURATION HYPERLIQUID ---
HL_PRIVATE_KEY = os.environ.get("HYPERLIQUID_PRIVATE_KEY", "").strip()
HL_WALLET_ADDRESS = os.environ.get("HYPERLIQUID_WALLET_ADDRESS", "").strip()
USE_TESTNET = os.environ.get("HYPERLIQUID_TESTNET", "false").lower() == "true"
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
# Capital simulé en paper trading : à régler sur le capital réel envisagé
# (DRY_RUN_BALANCE_USDC sur Render) pour que les tailles soient réalistes.
DRY_RUN_BALANCE_USDC = float(os.environ.get("DRY_RUN_BALANCE_USDC", "82.93"))
RUN_BOT_LOOP = os.environ.get("RUN_BOT_LOOP", "true").lower() == "true"

exchange_config = {
    "privateKey": HL_PRIVATE_KEY or None,
    "walletAddress": HL_WALLET_ADDRESS or None,
    "enableRateLimit": True,
    "timeout": 30000,
}
if USE_TESTNET:
    exchange_config["sandbox"] = True

exchange = ccxt.hyperliquid(exchange_config)

# --- CONFIGURATION TELEGRAM & DASHBOARD ---
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DASHBOARD_TOKEN = os.environ.get("DASHBOARD_TOKEN", "").strip()

# --- CONFIGURATION DU CERVEAU (BRAINBOT) ---
BRAIN_URL = os.environ.get(
    "BRAIN_URL", "https://brainbot-wknq.onrender.com/api/crypto/webhook"
).strip()
BRAIN_SCAN_URL = os.environ.get("BRAIN_SCAN_URL", "").strip()
BRAIN_CONFIG_URL = os.environ.get("BRAIN_CONFIG_URL", "").strip()
BRAIN_TOKEN = (
    os.environ.get("BRAIN_TOKEN", "").strip()
    or os.environ.get("ORCHESTRATOR_SECRET", "").strip()
    or os.environ.get("API_SECRET", "").strip()
)

# --- CONFIGURATION COPY-TRADING ON-CHAIN ---
COPY_TRADING_ENABLED = os.environ.get("COPY_TRADING_ENABLED", "false").lower() == "true"
COPY_MIN_DELTA_USDC = float(os.environ.get("COPY_MIN_DELTA_USDC", "10.0"))
COPY_OVERRIDE_TARGET = os.environ.get("COPY_TARGET_ADDRESS", "").strip()
BEST_TRADER_FILE = os.environ.get("BEST_TRADER_FILE", "best_trader.json").strip()
# Garde-fous copy (PR Copy fidèle) : risque par trade, levier plafonné,
# refus d'entrée si le prix a trop bougé depuis l'entrée du trader,
# sortie synchronisée après N confirmations d'absence/retournement.
COPY_MAX_LEVERAGE = int(os.environ.get("COPY_MAX_LEVERAGE", "10"))
COPY_RISK_PCT_PER_TRADE = float(os.environ.get("COPY_RISK_PCT_PER_TRADE", "1.0"))
COPY_SL_PCT = float(os.environ.get("COPY_SL_PCT", "0.5"))
COPY_MAX_ENTRY_DEVIATION_PCT = float(os.environ.get("COPY_MAX_ENTRY_DEVIATION_PCT", "0.25"))
COPY_EXIT_CONFIRMATIONS = int(os.environ.get("COPY_EXIT_CONFIRMATIONS", "2"))

# --- SCALPING CONTINU : PETITS GAINS FRÉQUENTS NETS DE FRAIS ---
LOOP_INTERVAL = int(os.environ.get("LOOP_INTERVAL", "12"))
PAIR_SLEEP_SECONDS = float(os.environ.get("PAIR_SLEEP_SECONDS", "0.6"))
USE_TICKER_ON_OPEN_POS = os.environ.get("USE_TICKER_ON_OPEN_POS", "true").lower() == "true"
MARKET_SLIPPAGE = float(os.environ.get("MARKET_SLIPPAGE", "0.0008"))
PLACE_EXCHANGE_SL_TP = os.environ.get("PLACE_EXCHANGE_SL_TP", "true").lower() == "true"
# Protections fail-safe (PR Protections) : un SL exchange non confirmé
# entraîne la fermeture immédiate de la position plutôt qu'un suivi logiciel seul.
REQUIRE_EXCHANGE_SL = os.environ.get("REQUIRE_EXCHANGE_SL", "true").lower() == "true"
PROTECTION_VERIFY_RETRIES = int(os.environ.get("PROTECTION_VERIFY_RETRIES", "2"))
# Borne d'exécution du SL trigger market : le prix limite Hyperliquid (p)
# doit dépasser largement le trigger, sinon un franchissement rapide
# laisse l'ordre non exécuté (incident OCO 24/12/2026 : stop-limit posé
# au prix exact du trigger, traversé sans clôture, -0,56 USDC manuel).
SL_TRIGGER_SLIPPAGE = float(os.environ.get("SL_TRIGGER_SLIPPAGE", "0.05"))

MAX_LEVERAGE = int(os.environ.get("MAX_LEVERAGE", os.environ.get("LEVERAGE", "40")))
LEVERAGE = MAX_LEVERAGE
USE_FULL_CAPITAL = os.environ.get("USE_FULL_CAPITAL", "false").lower() == "true"
MAX_MARGIN_USAGE_PCT = float(os.environ.get("MAX_MARGIN_USAGE_PCT", "65.0"))
MAX_OPEN_NOTIONAL_USDC = float(os.environ.get("MAX_OPEN_NOTIONAL_USDC", "350.0"))
UNIFORM_NOTIONAL = float(os.environ.get("UNIFORM_NOTIONAL", "250.0"))

MAX_POSITIONS_PER_SYMBOL = 1
MAX_TOTAL_POSITIONS = 1

# --- ROTATION STRICTE : OR EN SEMAINE / BTC LE WEEK-END ---
ENABLE_GOLD = os.environ.get("ENABLE_GOLD", "true").lower() == "true"
WEEKDAY_TRADES_GOLD = os.environ.get("WEEKDAY_TRADES_GOLD", "true").lower() == "true"
WEEKEND_TRADES_GOLD = os.environ.get("WEEKEND_TRADES_GOLD", "false").lower() == "true"

ENABLE_BTC = os.environ.get("ENABLE_BTC", "true").lower() == "true"
WEEKDAY_TRADES_BTC = os.environ.get("WEEKDAY_TRADES_BTC", "true")

# Keep-alive des autres services Render : ce bot est le seul éveillé en
# permanence (UptimeRobot, quota gratuit limité à un service). Il ping
# donc les 3 autres services pour les empêcher de s'endormir, en fil
# séparé pour ne jamais ralentir la boucle de trading. Le workflow
# GitHub keepalive.yml reste en filet de secours (ses runs planifiés
# sont irréguliers : 2 runs seulement la nuit du 2026-12-17).
KEEPALIVE_PING_ENABLED = os.environ.get("KEEPALIVE_PING_ENABLED", "true").lower() == "true"
KEEPALIVE_INTERVAL_SECONDS = float(os.environ.get("KEEPALIVE_INTERVAL_SECONDS", "600"))
KEEPALIVE_URLS = [
    u.strip() for u in os.environ.get(
        "KEEPALIVE_URLS",
        "https://assistant-perso-5u2m.onrender.com/health,"
        "https://nailsbypam-w5yg.onrender.com/healthz,"
        "https://brainbot-wknq.onrender.com/api/bots",
    ).split(",") if u.strip()
]
_keepalive_last_ping = 0.0
_keepalive_last_status: dict[str, str] = {}


def _keepalive_ping_all() -> None:
    for url in KEEPALIVE_URLS:
        try:
            resp = requests.get(url, timeout=25)
            _keepalive_last_status[url] = f"HTTP {resp.status_code}"
        except Exception as exc:  # jamais bloquant pour le trading
            _keepalive_last_status[url] = f"erreur {type(exc).__name__}"


def maybe_keepalive_ping() -> None:
    """Lance un ping keep-alive en fil séparé si l'intervalle est écoulé."""
    global _keepalive_last_ping
    if not KEEPALIVE_PING_ENABLED or not KEEPALIVE_URLS:
        return
    now = time.time()
    if now - _keepalive_last_ping < KEEPALIVE_INTERVAL_SECONDS:
        return
    _keepalive_last_ping = now
    threading.Thread(target=_keepalive_ping_all, daemon=True).start()
WEEKEND_TRADES_BTC = os.environ.get("WEEKEND_TRADES_BTC", "true").lower() == "true"
# Copie : suivre le trader or ET le trader BTC tous les jours (mode ALL).
# Décidé le 2026-12-16 : le scanner a qualifié un scalper BTC mais aucun
# scalper or ; limiter le BTC au week-end priverait le bot de trades.
# COPY_BTC_EVERY_DAY=false restaure l'ancien planning (or en semaine, BTC le week-end).
COPY_BTC_EVERY_DAY = os.environ.get("COPY_BTC_EVERY_DAY", "true").lower() == "true"
# Scalping professionnel autonome (4h biais / 1h structure / 15m déclencheur).
# Décidé le 2026-12-16 : le copy seul laisse passer les mouvements quand le
# trader suivi n'entre pas. Le copy garde la priorité ; le pro scalping ne
# trade que lorsque le bot est flat après le cycle copy, avec les mêmes
# garde-fous (risque 1 %, stop exchange vérifié, limites journalières).
PRO_SCALPING_ENABLED = os.environ.get("PRO_SCALPING_ENABLED", "true").lower() == "true"
# Stratégie v2 (2026-12-16) : risque 0,5 % pendant la phase de mesure
# (journal en R), pas de délai fixe après un stop — la garde « signal
# complet nouveau » (rearm) remplace le cooldown. PRO_COOLDOWN_SECONDS
# reste disponible en variable si un délai dur est souhaité un jour.
PRO_RISK_PCT_PER_TRADE = float(os.environ.get("PRO_RISK_PCT_PER_TRADE", "0.5"))
PRO_MAX_LEVERAGE = int(os.environ.get("PRO_MAX_LEVERAGE", "10"))
PRO_COOLDOWN_SECONDS = float(os.environ.get("PRO_COOLDOWN_SECONDS", "0"))
# OCO pré-ouverture US réel (variante B-large, us_open_oco.py), demandé
# explicitement par l'utilisateur le 2026-12-23 malgré une expectancy
# historique non prouvée (+0,07 R, n=33). DÉFAUT FALSE : aucun ordre
# tant que la variable n'est pas posée à true après merge/déploiement.
US_OPEN_OCO_ENABLED = os.environ.get("US_OPEN_OCO_ENABLED", "false").lower() == "true"
# Variante biais 15h SHADOW uniquement (preopen_bias_shadow.py) :
# mesure sans aucun ordre réel, activée par défaut comme instrument.
PREOPEN_BIAS_SHADOW_ENABLED = os.environ.get("PREOPEN_BIAS_SHADOW_ENABLED", "true").lower() == "true"

CLOSE_WRONG_WINDOW_POSITIONS = os.environ.get("CLOSE_WRONG_WINDOW_POSITIONS", "true").lower() == "true"

GOLD_NOTIONAL = float(os.environ.get("GOLD_NOTIONAL", str(UNIFORM_NOTIONAL)))
BTC_NOTIONAL = float(os.environ.get("BTC_NOTIONAL", str(UNIFORM_NOTIONAL)))

# Rythme de scalping : réactif sans mitraillage sur la même bougie
IMMEDIATE_REENTRY_ON_CLOSE = os.environ.get("IMMEDIATE_REENTRY_ON_CLOSE", "false").lower() == "true"
COOLDOWN_SECONDS_AFTER_CLOSE = int(os.environ.get("COOLDOWN_SECONDS_AFTER_CLOSE", "30"))
ALWAYS_TRADE_ON_CLOSE = False
SOFT_ENTRY_MODE = os.environ.get("SOFT_ENTRY_MODE", "true").lower() == "true"
MIN_ADX_ENTRY = float(os.environ.get("MIN_ADX_ENTRY", "14.0"))

# --- GESTION DU RISQUE & VERROUILLAGE DES PETITS GAINS NETS ---
MAX_LOSS_PER_TRADE_USDC = float(os.environ.get("MAX_LOSS_PER_TRADE_USDC", "1.25"))
TRAILING_CALLBACK_USDC = float(os.environ.get("TRAILING_CALLBACK_USDC", "0.18"))
TRAILING_EXTRA_OVER_FEES_USDC = float(os.environ.get("TRAILING_EXTRA_OVER_FEES_USDC", "0.15"))
MIN_TRAILING_ACTIVATION_NET_USDC = float(os.environ.get("MIN_TRAILING_ACTIVATION_NET_USDC", "0.45"))
MIN_NET_PROFIT_EXIT_USDC = float(os.environ.get("MIN_NET_PROFIT_EXIT_USDC", "0.25"))

STAGNATION_MAX_BARS = int(os.environ.get("STAGNATION_MAX_BARS", "5"))
MIN_MOVE_RATIO_FOR_STAGNATION = float(os.environ.get("MIN_MOVE_RATIO_FOR_STAGNATION", "0.0006"))

USE_MAKER_ENTRY = os.environ.get("USE_MAKER_ENTRY", "false").lower() == "true"
MAKER_ENTRY_TIMEOUT_SEC = float(os.environ.get("MAKER_ENTRY_TIMEOUT_SEC", "5.0"))
MAKER_ENTRY_OFFSET_PCT = float(os.environ.get("MAKER_ENTRY_OFFSET_PCT", "0.00002"))
MAKER_FALLBACK_MARKET = os.environ.get("MAKER_FALLBACK_MARKET", "true").lower() == "true"

TRADES_LOG_FILE = os.environ.get("TRADES_LOG_FILE", "trades_log.csv")
MAX_CONSECUTIVE_ERRORS = int(os.environ.get("MAX_CONSECUTIVE_ERRORS", "5"))
ERROR_BACKOFF_SEC = int(os.environ.get("ERROR_BACKOFF_SEC", "300"))

SCALP_BASE_TF = os.environ.get("SCALP_BASE_TF", "5m").strip() or "5m"
SCALP_HTF_TF = os.environ.get("SCALP_HTF_TF", "15m").strip() or "15m"
DEFAULT_MAX_HOLD_BARS = int(os.environ.get("DEFAULT_MAX_HOLD_BARS", "7"))
DEFAULT_ATR_SL_MULT = float(os.environ.get("DEFAULT_ATR_SL_MULT", "0.95"))
DEFAULT_ATR_TP_MULT = float(os.environ.get("DEFAULT_ATR_TP_MULT", "1.85"))
DEFAULT_TRAILING_DIST_MULT = float(os.environ.get("DEFAULT_TRAILING_DIST_MULT", "0.55"))
DEFAULT_COOLDOWN_BARS = max(1, int(os.environ.get("DEFAULT_COOLDOWN_BARS", "1")))

# Limites journalières actives par défaut (mettre 0 dans l'environnement pour désactiver explicitement)
MAX_DAILY_TRADES = int(os.environ.get("MAX_DAILY_TRADES", "20"))
MAX_DAILY_LOSSES = int(os.environ.get("MAX_DAILY_LOSSES", "5"))
MAX_CONSECUTIVE_LOSSES = int(os.environ.get("MAX_CONSECUTIVE_LOSSES", "3"))
MAX_DAILY_LOSS_PCT = float(os.environ.get("MAX_DAILY_LOSS_PCT", "3.0"))
CLOSE_POSITIONS_ON_DAILY_SL = os.environ.get("CLOSE_POSITIONS_ON_DAILY_SL", "true").lower() == "true"

STATE_FILE = os.environ.get("STATE_FILE", "bot_state.json")

EMA_FAST = 9
EMA_MEDIUM = 21
EMA_SLOW = 50
RSI_PERIOD = 7
ADX_PERIOD = 14
ATR_PERIOD = 14
VOL_SMA_PERIOD = 20

BTC_SYMBOL_KEY = "BTC-USD"
GOLD_SYMBOL_KEY = "GOLD-USD"


@dataclass
class ScalpingPairConfig:
    symbol: str
    asset_class: str
    base_tf: str
    htf_tf: str
    htf_ema_period: int
    leverage: int
    target_notional: float
    min_notional: float
    atr_sl_mult: float
    atr_tp_mult: float
    trailing_dist_mult: float
    fee_buffer_pct: float
    cooldown_bars: int
    max_hold_bars: int
    utc_start_hour: int
    utc_end_hour: int
    taker_fee: float = 0.00045
    slippage_pct: float = 0.0004
    min_hold_bars: int = 0
    enabled: bool = True


def _make_pair_cfg(
    symbol: str,
    asset_class: str,
    htf_tf: str,
    atr_sl_mult: float,
    atr_tp_mult: float,
    trailing_dist_mult: float,
    fee_buffer_pct: float,
    cooldown_bars: int,
    max_hold_bars: int,
    base_tf: str = "5m",
    utc_start_hour: int = 0,
    utc_end_hour: int = 24,
    target_notional: float | None = None,
    min_notional: float | None = None,
    leverage: int | None = None,
    taker_fee: float = 0.00045,
    slippage_pct: float = 0.0004,
    min_hold_bars: int = 0,
    enabled: bool = True,
) -> ScalpingPairConfig:
    raw_notional = float(target_notional if target_notional is not None else UNIFORM_NOTIONAL)
    notional_val = min(raw_notional, MAX_OPEN_NOTIONAL_USDC) if MAX_OPEN_NOTIONAL_USDC > 0 else raw_notional
    min_notional_val = float(min_notional if min_notional is not None else min(notional_val, 15.0))
    lev_val = int(leverage if leverage is not None else MAX_LEVERAGE)

    return ScalpingPairConfig(
        symbol=symbol,
        asset_class=asset_class,
        base_tf=base_tf,
        htf_tf=htf_tf,
        htf_ema_period=50,
        leverage=lev_val,
        target_notional=notional_val,
        min_notional=min_notional_val,
        atr_sl_mult=atr_sl_mult,
        atr_tp_mult=atr_tp_mult,
        trailing_dist_mult=max(0.20, trailing_dist_mult),
        fee_buffer_pct=max(0.0010, fee_buffer_pct),
        cooldown_bars=max(1, cooldown_bars),
        max_hold_bars=max(3, max_hold_bars),
        utc_start_hour=utc_start_hour,
        utc_end_hour=utc_end_hour,
        taker_fee=float(taker_fee),
        slippage_pct=float(slippage_pct),
        min_hold_bars=min_hold_bars,
        enabled=enabled,
    )


PAIR_CONFIGS: dict[str, ScalpingPairConfig] = {
    GOLD_SYMBOL_KEY: _make_pair_cfg(
        symbol=GOLD_SYMBOL_KEY,
        asset_class="gold",
        base_tf=SCALP_BASE_TF,
        htf_tf=SCALP_HTF_TF,
        atr_sl_mult=DEFAULT_ATR_SL_MULT,
        atr_tp_mult=DEFAULT_ATR_TP_MULT,
        trailing_dist_mult=DEFAULT_TRAILING_DIST_MULT,
        fee_buffer_pct=0.0018,
        cooldown_bars=DEFAULT_COOLDOWN_BARS,
        max_hold_bars=DEFAULT_MAX_HOLD_BARS,
        utc_start_hour=0,
        utc_end_hour=24,
        min_hold_bars=0,
        target_notional=GOLD_NOTIONAL,
        min_notional=15.0,
        slippage_pct=0.00045,
        enabled=ENABLE_GOLD,
    ),
    BTC_SYMBOL_KEY: _make_pair_cfg(
        symbol=BTC_SYMBOL_KEY,
        asset_class="major",
        base_tf=SCALP_BASE_TF,
        htf_tf=SCALP_HTF_TF,
        atr_sl_mult=DEFAULT_ATR_SL_MULT,
        atr_tp_mult=DEFAULT_ATR_TP_MULT,
        trailing_dist_mult=DEFAULT_TRAILING_DIST_MULT,
        fee_buffer_pct=0.0014,
        cooldown_bars=DEFAULT_COOLDOWN_BARS,
        max_hold_bars=DEFAULT_MAX_HOLD_BARS,
        utc_start_hour=0,
        utc_end_hour=24,
        min_hold_bars=0,
        target_notional=BTC_NOTIONAL,
        min_notional=15.0,
        slippage_pct=0.00025,
        enabled=ENABLE_BTC,
    ),
}

cryptos = [s for s in PAIR_CONFIGS.keys() if PAIR_CONFIGS[s].enabled]


def is_weekend_utc(now_utc: pd.Timestamp | None = None) -> bool:
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    return int(ts.weekday()) >= 5


def get_active_copy_asset_mode(now_utc: pd.Timestamp | None = None) -> str:
    if COPY_BTC_EVERY_DAY:
        return "ALL"
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    return "BTC_ONLY" if is_weekend_utc(ts) else "GOLD_ONLY"


def is_coin_allowed_for_copy(coin: str, now_utc: pd.Timestamp | None = None) -> bool:
    c = str(coin or "").strip().upper()
    if COPY_BTC_EVERY_DAY:
        return is_gold_coin(c) or is_btc_coin(c)
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    if is_weekend_utc(ts):
        return is_btc_coin(c)
    return is_gold_coin(c)


def get_active_window_notional(now_utc: pd.Timestamp | None = None) -> float:
    if not USE_FULL_CAPITAL:
        val = float(UNIFORM_NOTIONAL)
        return min(val, MAX_OPEN_NOTIONAL_USDC) if MAX_OPEN_NOTIONAL_USDC > 0 else val
    eq = max(float(last_free_usdc or 0.0), float(daily_start_equity or 0.0), 10.0)
    full = eq * max(MAX_LEVERAGE, 1) * (max(10.0, min(MAX_MARGIN_USAGE_PCT, 95.0)) / 100.0)
    if MAX_OPEN_NOTIONAL_USDC > 0:
        return min(full, MAX_OPEN_NOTIONAL_USDC)
    return round(full, 2)


def is_pair_allowed_for_schedule(cfg: ScalpingPairConfig, now_utc: pd.Timestamp | None = None) -> tuple[bool, str]:
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    weekend = is_weekend_utc(ts)
    if cfg.asset_class == "gold":
        if weekend and not WEEKEND_TRADES_GOLD:
            return False, "OR désactivé le week-end (BTC uniquement)"
        if not weekend and not WEEKDAY_TRADES_GOLD:
            return False, "OR désactivé en semaine"
        return True, ""
    if cfg.asset_class == "major":
        if weekend and not WEEKEND_TRADES_BTC:
            return False, "BTC désactivé le week-end"
        if not weekend and not WEEKDAY_TRADES_BTC:
            return False, "BTC désactivé en semaine (OR uniquement)"
        return True, ""
    return True, ""


def roundtrip_cost_pct(cfg: ScalpingPairConfig) -> float:
    return 2.0 * (float(cfg.taker_fee or 0.0) + float(cfg.slippage_pct or 0.0))


def estimate_roundtrip_fees_usdc(pos, cfg: ScalpingPairConfig) -> float:
    contracts = float(pos.get("contracts") or 0.0)
    entry = float(pos.get("entry_price") or 0.0)
    notional = float(pos.get("notional") or 0.0)
    if notional <= 0 and contracts > 0 and entry > 0:
        notional = contracts * entry
    if notional <= 0:
        notional = float(cfg.target_notional or UNIFORM_NOTIONAL)
    return max(0.001, notional * roundtrip_cost_pct(cfg))


daily_trades = 0
daily_losses = 0
consecutive_losses = 0
daily_realized_pnl_usdc = 0.0
daily_start_equity = None
current_day = pd.Timestamp.now("UTC").date()
last_scan_utc = None
scan_phase = "Initialisation..."
last_free_usdc = 0.0
loop_start_ts_ms = int(pd.Timestamp.now("UTC").timestamp() * 1000)
seen_trade_ids: set[str] = set()
consecutive_network_errors = 0

brain_last_status = "jamais envoyé"
brain_last_error = ""
brain_last_ok_utc = None

copy_active_target: dict | None = None
copy_last_status = "Initialisation..."
pro_last_status = "Initialisation..."
pro_last_eval: dict[str, dict] = {}
copy_last_targets: dict = {}
copy_active_asset_mode = get_active_copy_asset_mode()
copy_opened_symbols: set[str] = set()

last_trade_bar_ts = {sym: None for sym in cryptos}
last_close_epoch_sec = {sym: 0.0 for sym in cryptos}
# Stratégie v2 : garde « signal complet nouveau » après un stop perdant
# (par symbole) et journal des trades clos (résultats en R, raisons de
# sortie), persistés via daily_state/brainbot pour les bilans J+3/J+7.
pro_rearm_state: dict[str, dict] = {}
trade_journal: list[dict] = []
# Variante momentum en ombre (shadow_momentum) : positions simulées et
# journal, persistés via daily_state. Aucun ordre réel n'en sort.
shadow_positions: dict[str, dict] = {}
shadow_journal: list[dict] = []
shadow_last_status: str = ""
# OCO pré-ouverture US : état du jour (pose/déclenchement/expiration/
# sortie) + journal détaillé, persistés via daily_state/brainbot pour
# l'idempotence après redémarrage (jamais de double pose le même jour).
us_open_oco_state: dict = {}
us_open_oco_journal: list[dict] = []
us_open_oco_last_status: str = "Désactivé (US_OPEN_OCO_ENABLED=false)"
preopen_bias_shadow_state: dict = {}
preopen_bias_shadow_journal: list[dict] = []
preopen_bias_shadow_last_status: str = ""
_journal_pending_meta: dict[str, dict] = {}
# Positions de traders déjà stoppées en copie : ne jamais re-copier la
# même position (même trader, même coin, même sens, entrée proche) —
# le 2026-12-16, le bot a re-copié 42 s après le stop la position encore
# ouverte du trader suivi.
stopped_copy_positions: list[dict] = []
last_closed_side = {sym: None for sym in cryptos}
active_position_meta = {}
# Fail-closed : snapshots consécutifs où un symbole suivi est absent de
# l'exchange. Les protections ne sont annulées qu'après confirmation
# répétée (une liste vide isolée peut être un glitch API, pas une clôture).
missing_position_confirmations: dict[str, int] = {}
MISSING_POSITION_CONFIRMATIONS_REQUIRED = 3
dry_run_positions = {}
dry_realized_total_usdc = 0.0  # PnL net cumulé du paper trading (capital simulé composé)

last_pair_lines = {sym: "En attente du premier scan..." for sym in cryptos}
last_pair_analysis = {
    sym: {
        "symbol": sym,
        "status": "En attente",
        "price": None,
        "rsi": None,
        "vol_ratio": None,
        "atr_pct": None,
        "adx": None,
        "ema9": None,
        "ema21": None,
        "ema50": None,
        "setup": "Aucun",
        "detail": "En attente...",
    }
    for sym in cryptos
}

recent_events = deque(maxlen=40)
recent_trades = deque(maxlen=25)
state_lock = threading.Lock()
markets_loaded = False
bot_thread_started = False
bot_thread = None
bot_loop_last_heartbeat_ts = 0.0
bot_loop_last_error = ""
bot_loop_consecutive_errors = 0


def is_429_error(exc: Exception) -> bool:
    txt = str(exc).lower()
    return "429" in txt or "too many requests" in txt or "rate limit" in txt


def loop_error_backoff_seconds(exc, consecutive_errors):
    base = 60.0 if is_429_error(exc) else 15.0
    return min(300.0, base * (2 ** max(0, consecutive_errors - 1)))


def bot_health_status(now_ts=None):
    if not RUN_BOT_LOOP:
        return "ok", 200
    now_ts = time.time() if now_ts is None else now_ts
    alive = bool(bot_thread is not None and bot_thread.is_alive())
    heartbeat_age = now_ts - bot_loop_last_heartbeat_ts if bot_loop_last_heartbeat_ts else None
    stale_after = max(360.0, LOOP_INTERVAL * 10.0)
    if not alive or heartbeat_age is None or heartbeat_age > stale_after:
        return "degraded", 503
    return "ok", 200


def call_with_429_retry(fn, *args, max_retries=3, base_delay=4.0, **kwargs):
    delay = base_delay
    for attempt in range(max_retries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if is_429_error(e) and attempt < max_retries:
                print(f"⏳ Rate limit 429 rencontré, pause {delay:.1f}s avant réessai ({attempt + 1}/{max_retries})...", flush=True)
                time.sleep(delay)
                delay *= 1.8
                continue
            raise


def _fetch_ohlcv_safe(symbol: str, timeframe: str, limit: int, dex_key: str = ""):
    params = {"dex": dex_key} if dex_key else {}
    if params:
        try:
            data = call_with_429_retry(exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit, params=params)
            if data:
                return data
        except TypeError:
            pass
    return call_with_429_retry(exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)


def compute_usdc_sl_price(side: str, entry: float, contracts: float, max_loss_usdc: float) -> float:
    if contracts <= 0 or entry <= 0 or max_loss_usdc <= 0:
        return entry * (0.995 if side == "long" else 1.005)
    delta_px = max_loss_usdc / contracts
    if side == "long":
        return max(0.01, entry - delta_px)
    return entry + delta_px


def compute_usdc_trailing_sl_price(side: str, entry: float, contracts: float, target_locked_pnl_usdc: float) -> float:
    if contracts <= 0 or entry <= 0:
        return entry
    delta_px = target_locked_pnl_usdc / contracts
    if side == "long":
        return max(0.01, entry + delta_px)
    return max(0.01, entry - delta_px)


def _build_daily_state_dict() -> dict:
    """État journalier sérialisable (fichier local + sauvegarde brainbot)."""
    with state_lock:
        serialized_meta = {}
        for k, m in active_position_meta.items():
            serialized_meta[k] = {
                "side": m.get("side"),
                "entry_price": float(m.get("entry_price") or 0.0),
                "entry_bar_ts": int(m.get("entry_bar_ts") or 0),
                "peak_price": float(m.get("peak_price") or 0.0),
                "trough_price": float(m.get("trough_price") or 0.0),
                "peak_pnl_usdc": float(m.get("peak_pnl_usdc") or 0.0),
                "peak_net_pnl_usdc": float(m.get("peak_net_pnl_usdc") or 0.0),
                "trailing_active": bool(m.get("trailing_active", False)),
                "initial_sl_price": float(m.get("initial_sl_price") or 0.0),
                "last_synced_sl": m.get("last_synced_sl"),
                "tp_price": float(m.get("tp_price") or 0.0),
                "source": str(m.get("source") or "scalping"),
                "copy_coin": str(m.get("copy_coin") or ""),
                "copy_trader_address": str(m.get("copy_trader_address") or ""),
                "copy_risk_usdc": float(m.get("copy_risk_usdc") or 0.0),
                "copy_exit_confirmations": int(m.get("copy_exit_confirmations") or 0),
                "pro_risk_usdc": float(m.get("pro_risk_usdc") or 0.0),
                "pro_sl_pct": float(m.get("pro_sl_pct") or 0.0),
                "pro_tp_pct": float(m.get("pro_tp_pct") or 0.0),
                "pro_peak_r": float(m.get("pro_peak_r") or 0.0),
                "oco_risk_usdc": float(m.get("oco_risk_usdc") or 0.0),
                "oco_date_ny": str(m.get("oco_date_ny") or ""),
                "oco_trigger_price": float(m.get("oco_trigger_price") or 0.0),
                "oco_range_high": float(m.get("oco_range_high") or 0.0),
                "oco_range_low": float(m.get("oco_range_low") or 0.0),
            }
        return {
            "current_day": str(current_day),
            "daily_trades": int(daily_trades),
            "daily_losses": int(daily_losses),
            "consecutive_losses": int(consecutive_losses),
            "daily_realized_pnl_usdc": float(daily_realized_pnl_usdc),
            "dry_realized_total_usdc": float(dry_realized_total_usdc),
            "daily_start_equity": daily_start_equity,
            "copy_trading_enabled": bool(COPY_TRADING_ENABLED),
            "copy_active_target": copy_active_target,
            "copy_opened_symbols": list(copy_opened_symbols),
            "seen_trade_ids": list(seen_trade_ids)[-200:],
            "last_trade_bar_ts": {k: int(v) for k, v in last_trade_bar_ts.items() if v is not None},
            "last_close_epoch_sec": {k: float(v) for k, v in last_close_epoch_sec.items() if float(v or 0.0) > 0.0},
            "last_closed_side": {k: v for k, v in last_closed_side.items() if v in ("long", "short")},
            "active_position_meta": serialized_meta,
            "missing_position_confirmations": {k: int(v) for k, v in missing_position_confirmations.items() if int(v or 0) > 0},
            "pro_rearm_state": {k: dict(v) for k, v in pro_rearm_state.items() if isinstance(v, dict)},
            "trade_journal": list(trade_journal)[-100:],
            "shadow_positions": {k: dict(v) for k, v in shadow_positions.items() if isinstance(v, dict)},
            "shadow_journal": list(shadow_journal)[-200:],
            "us_open_oco_state": dict(us_open_oco_state),
            "us_open_oco_journal": list(us_open_oco_journal)[-200:],
            "preopen_bias_shadow_state": dict(preopen_bias_shadow_state),
            "preopen_bias_shadow_journal": list(preopen_bias_shadow_journal)[-200:],
            "stopped_copy_positions": [dict(x) for x in stopped_copy_positions][-50:],
        }


def save_daily_state():
    try:
        state = _build_daily_state_dict()
        tmp_path = STATE_FILE + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(state, f)
        os.replace(tmp_path, STATE_FILE)
    except Exception as e:
        print(f"⚠️ Impossible de sauvegarder l'état journalier: {e}", flush=True)


def _apply_daily_state_dict(state: dict) -> bool:
    """Applique un état journalier (fichier ou brainbot). True si même jour."""
    global current_day, daily_trades, daily_losses, consecutive_losses
    global daily_realized_pnl_usdc, daily_start_equity, last_trade_bar_ts, dry_realized_total_usdc
    global last_close_epoch_sec, last_closed_side, active_position_meta, seen_trade_ids
    global COPY_TRADING_ENABLED, copy_active_target, copy_opened_symbols
    global pro_rearm_state, trade_journal, stopped_copy_positions
    global missing_position_confirmations
    global shadow_positions, shadow_journal
    global us_open_oco_state, us_open_oco_journal
    global preopen_bias_shadow_state, preopen_bias_shadow_journal
    try:
        today_str = str(pd.Timestamp.now("UTC").date())
        saved_day = state.get("current_day")
        saved_meta = state.get("active_position_meta", {}) or {}
        saved_sides = state.get("last_closed_side", {}) or {}
        saved_close_sec = state.get("last_close_epoch_sec", {}) or {}
        saved_tids = state.get("seen_trade_ids", []) or []
        saved_copy_syms = state.get("copy_opened_symbols", []) or []
        with state_lock:
            if "copy_trading_enabled" in state and os.environ.get("COPY_TRADING_ENABLED") is None:
                COPY_TRADING_ENABLED = bool(state["copy_trading_enabled"])
            if isinstance(state.get("copy_active_target"), dict):
                copy_active_target = state["copy_active_target"]
            copy_opened_symbols = {str(x) for x in saved_copy_syms if x}
            seen_trade_ids = {str(x) for x in saved_tids if x}
            for k, v in saved_sides.items():
                if v in ("long", "short"):
                    last_closed_side[k] = v
            for k, v in saved_close_sec.items():
                try:
                    last_close_epoch_sec[k] = float(v or 0.0)
                except Exception:
                    pass
            saved_rearm = state.get("pro_rearm_state", {}) or {}
            pro_rearm_state = {
                str(k): dict(v) for k, v in saved_rearm.items() if isinstance(v, dict)
            }
            saved_journal = state.get("trade_journal", []) or []
            trade_journal = [dict(x) for x in saved_journal if isinstance(x, dict)][-100:]
            saved_missing = state.get("missing_position_confirmations", {}) or {}
            missing_position_confirmations = {
                str(k): int(v) for k, v in saved_missing.items()
                if isinstance(v, (int, float)) and int(v) > 0
            }
            saved_stopped = state.get("stopped_copy_positions", []) or []
            stopped_copy_positions = [dict(x) for x in saved_stopped if isinstance(x, dict)][-50:]
            # L'état ombre survit au changement de jour (positions 48 h max).
            saved_shadow_pos = state.get("shadow_positions", {}) or {}
            shadow_positions = {
                str(k): dict(v) for k, v in saved_shadow_pos.items() if isinstance(v, dict)
            }
            saved_shadow_journal = state.get("shadow_journal", []) or []
            shadow_journal = [dict(x) for x in saved_shadow_journal if isinstance(x, dict)][-200:]
            # L'état OCO survit au changement de jour UTC : des ordres
            # posés/une position ouverte doivent être gérés (annulation,
            # sortie) même après un redémarrage, jamais reposés.
            saved_oco_state = state.get("us_open_oco_state", {}) or {}
            us_open_oco_state = dict(saved_oco_state) if isinstance(saved_oco_state, dict) else {}
            saved_oco_journal = state.get("us_open_oco_journal", []) or []
            us_open_oco_journal = [dict(x) for x in saved_oco_journal if isinstance(x, dict)][-200:]
            saved_pb_state = state.get("preopen_bias_shadow_state", {}) or {}
            preopen_bias_shadow_state = dict(saved_pb_state) if isinstance(saved_pb_state, dict) else {}
            saved_pb_journal = state.get("preopen_bias_shadow_journal", []) or []
            preopen_bias_shadow_journal = [dict(x) for x in saved_pb_journal if isinstance(x, dict)][-200:]
            if saved_day != today_str:
                # Le capital simulé cumulé survit au changement de jour.
                dry_realized_total_usdc = float(state.get("dry_realized_total_usdc", 0.0))
                active_position_meta = {
                    k: dict(v) for k, v in saved_meta.items() if isinstance(v, dict)
                }
                return False
            daily_trades = int(state.get("daily_trades", 0))
            daily_losses = int(state.get("daily_losses", 0))
            consecutive_losses = int(state.get("consecutive_losses", 0))
            daily_realized_pnl_usdc = float(state.get("daily_realized_pnl_usdc", 0.0))
            dry_realized_total_usdc = float(state.get("dry_realized_total_usdc", 0.0))
            daily_start_equity = state.get("daily_start_equity")
            saved_bar_ts = state.get("last_trade_bar_ts", {}) or {}
            for k, v in saved_bar_ts.items():
                if k in last_trade_bar_ts:
                    try:
                        last_trade_bar_ts[k] = int(v)
                    except Exception:
                        pass
            active_position_meta = {
                k: dict(v) for k, v in saved_meta.items() if isinstance(v, dict)
            }
            return True
    except Exception as e:
        print(f"⚠️ Impossible de charger l'état journalier: {e}", flush=True)
        return False


def load_daily_state():
    try:
        if not os.path.exists(STATE_FILE):
            return
        with open(STATE_FILE, "r") as f:
            state = json.load(f)
        _apply_daily_state_dict(state)
    except Exception as e:
        print(f"⚠️ Impossible de charger l'état journalier: {e}", flush=True)


def restore_daily_state_from_brain():
    """Restaure les compteurs journaliers depuis brainbot après un redéploiement.

    Le fichier local (bot_state.json) est éphémère sur Render : chaque
    redéploiement (toutes les 6 h via le scanner) remettait les compteurs
    à zéro, contournant la limite de perte journalière. Chaque rapport de
    scan embarque désormais l'état journalier ; au démarrage, on le relit
    via le détail brainbot (accès complet par secret d'orchestrateur) et
    on ne l'applique que s'il est du jour même et au moins aussi avancé
    que l'état local (trades + pertes). Échec = comportement local actuel.
    """
    if not BRAIN_URL:
        return
    base = BRAIN_URL.rstrip("/")
    for suffix in ("/api/crypto/webhook", "/webhook"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    detail_url = f"{base}/api/bots/crypto/detail"
    headers = {}
    if BRAIN_TOKEN:
        headers["Authorization"] = f"Bearer {BRAIN_TOKEN}"
        headers["X-Orchestrator-Secret"] = BRAIN_TOKEN
    try:
        resp = requests.get(detail_url, headers=headers, timeout=8)
        if not (200 <= resp.status_code < 300):
            print(f"ℹ️ Restauration brainbot indisponible (HTTP {resp.status_code})", flush=True)
            return
        data = resp.json() or {}
        if data.get("redacted"):
            print("ℹ️ Restauration brainbot refusée (vue expurgée, secret ?)", flush=True)
            return
        state = ((data.get("state") or {}).get("raw_payload") or {}).get("daily_state") or {}
        if not isinstance(state, dict) or not state:
            print("ℹ️ Aucun état journalier sauvegardé sur brainbot", flush=True)
            return
        today_str = str(pd.Timestamp.now("UTC").date())
        if str(state.get("current_day")) != today_str:
            print("ℹ️ État brainbot d'un autre jour, ignoré", flush=True)
            return
        with state_lock:
            local_progress = int(daily_trades) + int(daily_losses)
        brain_progress = int(state.get("daily_trades") or 0) + int(state.get("daily_losses") or 0)
        if brain_progress < local_progress:
            print("ℹ️ État local plus avancé que brainbot, conservation locale", flush=True)
            return
        if _apply_daily_state_dict(state):
            with state_lock:
                restored = (daily_trades, daily_losses, consecutive_losses, daily_realized_pnl_usdc)
            print(
                f"♻️ Compteurs journaliers restaurés depuis brainbot : "
                f"trades={restored[0]} pertes={restored[1]} consécutives={restored[2]} PnL jour={restored[3]:+.2f} USDC",
                flush=True,
            )
            save_daily_state()
    except Exception as e:
        print(f"⚠️ Restauration brainbot impossible: {e}", flush=True)


def fetch_optional_brain_config():
    global COPY_TRADING_ENABLED, COPY_OVERRIDE_TARGET
    cfg_url = BRAIN_CONFIG_URL
    if not cfg_url and BRAIN_URL:
        if "/api/crypto/webhook" in BRAIN_URL:
            cfg_url = BRAIN_URL.replace("/api/crypto/webhook", "/api/crypto/config")
    if not cfg_url:
        return
    headers = {}
    if BRAIN_TOKEN:
        headers["Authorization"] = f"Bearer {BRAIN_TOKEN}"
        headers["X-Brain-Token"] = BRAIN_TOKEN
    try:
        resp = requests.get(cfg_url, headers=headers, timeout=5)
        if 200 <= resp.status_code < 300:
            data = resp.json() or {}
            with state_lock:
                if "copy_trading_enabled" in data and os.environ.get("COPY_TRADING_ENABLED") is None:
                    COPY_TRADING_ENABLED = bool(data["copy_trading_enabled"])
                if data.get("copy_target_address") and not os.environ.get("COPY_TARGET_ADDRESS"):
                    COPY_OVERRIDE_TARGET = str(data["copy_target_address"]).strip()
    except Exception:
        pass


@app.route("/health")
def health():
    # Endpoint public pour le health check Render : informations minimales uniquement.
    status, code = bot_health_status()
    return jsonify({
        "status": status,
        "last_scan_utc": last_scan_utc,
        "bot_loop_alive": bool(bot_thread is not None and bot_thread.is_alive()),
        "bot_loop_last_error": bot_loop_last_error,
        "bot_loop_consecutive_errors": bot_loop_consecutive_errors,
    }), code


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "Hyperliquid Scalper",
        "short_name": "Scalper",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#0f172a",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    })


@app.route("/sw.js")
def service_worker():
    js = """
    self.addEventListener('install', (e) => {
      self.skipWaiting();
    });
    self.addEventListener('activate', (e) => {
      e.waitUntil(
        caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
          .then(() => self.clients.claim())
      );
    });
    self.addEventListener('fetch', (e) => {
      const url = new URL(e.request.url);
      if (url.pathname === '/' || url.pathname === '/dashboard' || url.pathname === '/status') {
        e.respondWith(fetch(e.request, { cache: 'no-store' }));
        return;
      }
      e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
    });
    """
    return Response(js, mimetype="application/javascript", headers={"Cache-Control": "no-store"})


@app.route("/icon.svg")
def icon():
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <defs>
        <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#0f172a" />
          <stop offset="100%" stop-color="#1e293b" />
        </linearGradient>
        <linearGradient id="line" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#34d399" />
          <stop offset="100%" stop-color="#3b82f6" />
        </linearGradient>
      </defs>
      <rect width="100" height="100" rx="22" fill="url(#bg)"/>
      <path d="M 20 75 L 40 50 L 60 65 L 80 25" stroke="url(#line)" stroke-width="6" fill="none" stroke-linejoin="round" stroke-linecap="round"/>
      <circle cx="80" cy="25" r="6" fill="#60a5fa" />
    </svg>"""
    return Response(svg, mimetype="image/svg+xml")


def log_event(message, is_trade=False):
    now_utc = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
    entry = f"[{now_utc}] {message}"
    with state_lock:
        recent_events.appendleft(entry)
        if is_trade:
            recent_trades.appendleft(entry)


def append_trade_to_csv(symbol, side, entry_price, exit_price, contracts, notional,
                         gross_pnl, fee_paid, net_pnl, fee_source, reason, exit_bar_ts=None):
    try:
        file_exists = os.path.exists(TRADES_LOG_FILE)
        with open(TRADES_LOG_FILE, "a", newline="") as f:
            if not file_exists:
                f.write(
                    "timestamp_utc,symbol,side,entry_price,exit_price,contracts,notional,"
                    "gross_pnl_usdc,fee_usdc,net_pnl_usdc,fee_source,reason,exit_bar_ts\n"
                )
            now = pd.Timestamp.now("UTC").isoformat()
            f.write(
                f"{now},{symbol},{side},{entry_price},{exit_price},{contracts},{notional:.4f},"
                f"{gross_pnl:.4f},{fee_paid:.4f},{net_pnl:.4f},{fee_source},{reason},{exit_bar_ts or ''}\n"
            )
    except Exception as e:
        print(f"⚠️ Impossible d'écrire dans {TRADES_LOG_FILE}: {e}", flush=True)


def send_telegram_message(message):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
            requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=10)
        except Exception as e:
            print(f"Erreur Telegram: {e}", flush=True)


def _brain_headers() -> dict:
    headers = {"Content-Type": "application/json"}
    if BRAIN_TOKEN:
        headers["Authorization"] = f"Bearer {BRAIN_TOKEN}"
        headers["X-Brain-Token"] = BRAIN_TOKEN
        headers["X-Orchestrator-Secret"] = BRAIN_TOKEN
        headers["X-Api-Key"] = BRAIN_TOKEN
    return headers


def _post_brain_json(url: str, payload: dict, label: str) -> bool:
    global brain_last_status, brain_last_error, brain_last_ok_utc
    if not url:
        return False
    headers = _brain_headers()
    last_err = ""
    for attempt in range(2):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=8)
            if 200 <= resp.status_code < 300:
                now_utc = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
                with state_lock:
                    brain_last_status = f"HTTP {resp.status_code} ({label})"
                    brain_last_error = ""
                    brain_last_ok_utc = now_utc
                return True
            last_err = f"HTTP {resp.status_code} sur {url}: {(resp.text or '')[:160]}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
        if attempt == 0:
            time.sleep(0.8)

    with state_lock:
        brain_last_status = f"Erreur ({label})"
        brain_last_error = last_err
    return False


def envoyer_au_cerveau(action, coin, reason, balance):
    if not BRAIN_URL:
        return
    payload = {
        "type": "event",
        "action": action,
        "coin": coin,
        "symbol": coin,
        "reason": reason,
        "balance": round(float(balance or 0.0), 4),
    }
    _post_brain_json(BRAIN_URL, payload, "webhook")


def envoyer_scan_au_cerveau(
    now_str,
    free_usdc,
    used_margin_usdc,
    total_open_positions,
    trades_now,
    pnl_day_now,
    losses_now,
    pair_results,
):
    if not BRAIN_URL and not BRAIN_SCAN_URL:
        return

    if BRAIN_SCAN_URL:
        scan_url = BRAIN_SCAN_URL
    elif BRAIN_URL.endswith("/webhook"):
        scan_url = BRAIN_URL[:-8] + "/scan"
    else:
        scan_url = BRAIN_URL

    bal_val = round(float(free_usdc or 0.0), 2)
    active_notional_val = round(get_active_window_notional(), 2)
    with state_lock:
        copy_enabled_now = COPY_TRADING_ENABLED
        copy_target_now = copy_active_target
        copy_status_now = copy_last_status
        copy_asset_now = copy_active_asset_mode
        journal_recent = list(trade_journal)[-10:]
        pro_status_now = pro_last_status
        pro_eval_now = {k: dict(v) for k, v in pro_last_eval.items()}

    copy_summary_fr = "Copy-Trading désactivé"
    if copy_enabled_now and isinstance(copy_target_now, dict) and copy_target_now.get("address"):
        addr = copy_target_now["address"]
        short_a = f"{addr[:6]}...{addr[-4:]}"
        cap = copy_target_now.get("account_value", "-")
        wr = copy_target_now.get("win_rate_pct", "-")
        pnl_m = copy_target_now.get("pnl_month", "-")
        pos_c = copy_target_now.get("open_positions_count", 0)
        copy_summary_fr = (
            f"Copy ({copy_asset_now}) : {short_a} | Capital: {cap}$ | "
            f"Gain 30j: +{pnl_m}$ | WinRate: {wr}% | Pos cible: {pos_c}"
        )

    payload = {
        "type": "scan",
        "source": "bot.py",
        "time": now_str,
        "timestamp_utc": now_str,
        "balance": bal_val,
        "free_usdc": bal_val,
        "margin_used": round(float(used_margin_usdc or 0.0), 2),
        "positions_open": int(total_open_positions or 0),
        "max_positions": 1,
        "stake": float(UNIFORM_NOTIONAL),
        "trade_journal_recent": journal_recent,
        "active_notional": active_notional_val,
        "trades": int(trades_now or 0),
        "daily_trades": int(trades_now or 0),
        "pnl_day": round(float(pnl_day_now or 0.0), 2),
        "daily_pnl": round(float(pnl_day_now or 0.0), 2),
        "losses": int(losses_now or 0),
        "daily_losses": int(losses_now or 0),
        "copy_trading_enabled": copy_enabled_now,
        "copy_asset_mode": copy_asset_now,
        "copy_status": copy_status_now,
        "copy_summary_fr": copy_summary_fr,
        "copy_target": copy_target_now,
        "pairs": pair_results,
        "pro_status": pro_status_now,
        "pro_eval": pro_eval_now,
        "shadow_status": shadow_last_status,
        "shadow_positions": {k: dict(v) for k, v in shadow_positions.items()},
        "shadow_journal_recent": list(shadow_journal)[-10:],
        "shadow_stats": shadow_momentum.shadow_stats(list(shadow_journal)),
        "us_open_oco_enabled": bool(US_OPEN_OCO_ENABLED),
        "us_open_oco_status": us_open_oco_last_status,
        "us_open_oco_state": dict(us_open_oco_state),
        "us_open_oco_journal_recent": list(us_open_oco_journal)[-10:],
        "preopen_bias_shadow_enabled": bool(PREOPEN_BIAS_SHADOW_ENABLED),
        "preopen_bias_shadow_status": preopen_bias_shadow_last_status,
        "preopen_bias_shadow_state": dict(preopen_bias_shadow_state),
        "preopen_bias_shadow_journal_recent": list(preopen_bias_shadow_journal)[-10:],
        "preopen_bias_shadow_stats": preopen_bias_shadow.shadow_stats(list(preopen_bias_shadow_journal)),
        # Sauvegarde de l'état journalier : relue au démarrage après un
        # redéploiement Render (le fichier local est éphémère).
        "daily_state": _build_daily_state_dict(),
    }

    ok = _post_brain_json(scan_url, payload, "scan")
    if not ok and BRAIN_URL and scan_url != BRAIN_URL:
        with state_lock:
            err_txt = brain_last_error
        if "HTTP 404" in err_txt or "HTTP 405" in err_txt:
            _post_brain_json(BRAIN_URL, payload, "webhook-fallback")


def ensure_markets_loaded():
    global markets_loaded
    if not markets_loaded:
        call_with_429_retry(exchange.load_markets)
        markets_loaded = True


def _has_market(symbol: str) -> bool:
    if not symbol:
        return False
    try:
        ensure_markets_loaded()
        return symbol in (exchange.markets or {})
    except Exception:
        return False


def _safe_price_precision(symbol: str, raw_price: float) -> float:
    if DRY_RUN or not _has_market(symbol):
        return round(float(raw_price), 6)
    try:
        return float(exchange.price_to_precision(symbol, raw_price))
    except Exception:
        return round(float(raw_price), 6)


def _safe_amount_precision(symbol: str, raw_amount: float) -> float:
    if DRY_RUN or not _has_market(symbol):
        return round(float(raw_amount), 6)
    try:
        return float(exchange.amount_to_precision(symbol, raw_amount))
    except Exception:
        return round(float(raw_amount), 6)


def is_spot_symbol(symbol):
    try:
        ensure_markets_loaded()
        market = (exchange.markets or {}).get(symbol) or {}
        if market.get("spot") is True:
            return True
    except Exception:
        pass
    return ":" not in symbol and "-" not in symbol


def _dex_key_for_symbol(symbol: str) -> str:
    base = symbol.split("/")[0].upper()
    if ":" in base:
        return base.split(":", 1)[0].lower()
    if "-" in base:
        prefix = base.split("-", 1)[0].lower()
        if prefix not in ("btc", "eth", "sol", "xau", "paxg"):
            return prefix
    return ""


def get_max_leverage_for_symbol(symbol: str, cfg: ScalpingPairConfig | None = None) -> int:
    cap_env = max(int(MAX_LEVERAGE or 1), 1)
    cfg_lev = int((cfg.leverage if cfg and cfg.leverage else cap_env))
    max_allowed = min(cap_env, max(cfg_lev, 1))
    try:
        ensure_markets_loaded()
        market = (exchange.markets or {}).get(symbol) or {}
        limits = market.get("limits") or {}
        lev_lim = (limits.get("leverage") or {}).get("max")
        info = market.get("info") or {}
        info_max = info.get("maxLeverage")
        ex_vals = [float(v) for v in (lev_lim, info_max) if v is not None and float(v) > 0]
        if ex_vals:
            return max(1, int(min(max_allowed, min(ex_vals))))
    except Exception:
        pass
    return max(1, max_allowed)


def tf_to_seconds(tf: str) -> int:
    unit = tf[-1].lower()
    val = int(tf[:-1])
    if unit == "m":
        return val * 60
    if unit == "h":
        return val * 3600
    if unit == "d":
        return val * 86400
    return 300


def elapsed_bars_between(start_ts: int, end_ts: int, tf_sec: int) -> int:
    diff = max(0, int(end_ts) - int(start_ts))
    if int(end_ts) > 10**11 or int(start_ts) > 10**11:
        diff //= 1000
    return int(diff // max(int(tf_sec), 60))


def is_within_utc_window(utc_hour: int, start_h: int, end_h: int) -> bool:
    if start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= utc_hour < end_h
    return utc_hour >= start_h or utc_hour < end_h


def _replace_symbol_in_state(old_keys: tuple[str, ...], chosen: str, label: str, match_kind: str):
    dex_key = _dex_key_for_symbol(chosen)
    dex_info = f" | DEX={dex_key}" if dex_key else ""
    mode_txt = "SPOT" if is_spot_symbol(chosen) else "PERP"

    with state_lock:
        cfg = None
        replaced_key = None
        for k in old_keys:
            if k in PAIR_CONFIGS:
                cfg = PAIR_CONFIGS.pop(k)
                replaced_key = k
                break

        if cfg is not None:
            cfg.symbol = chosen
            PAIR_CONFIGS[chosen] = cfg

        if replaced_key and replaced_key in cryptos:
            idx = cryptos.index(replaced_key)
            cryptos[idx] = chosen
        elif chosen not in cryptos:
            cryptos.append(chosen)

        last_trade_bar_ts.setdefault(chosen, None)
        last_close_epoch_sec.setdefault(chosen, 0.0)
        last_closed_side.setdefault(chosen, None)
        last_pair_lines.setdefault(chosen, "En attente du premier scan...")
        last_pair_analysis.setdefault(
            chosen,
            {
                "symbol": chosen,
                "status": "En attente",
                "price": None,
                "rsi": None,
                "vol_ratio": None,
                "atr_pct": None,
                "adx": None,
                "ema9": None,
                "ema21": None,
                "ema50": None,
                "setup": "Aucun",
                "detail": "En attente...",
            },
        )
        if replaced_key and chosen != replaced_key:
            last_trade_bar_ts.pop(replaced_key, None)
            last_close_epoch_sec.pop(replaced_key, None)
            last_closed_side.pop(replaced_key, None)
            last_pair_lines.pop(replaced_key, None)
            last_pair_analysis.pop(replaced_key, None)

    msg = f"📌 Symbole {label} résolu sur Hyperliquid : {chosen} ({mode_txt}, {match_kind}{dex_info})"
    print(msg, flush=True)
    log_event(msg, is_trade=False)
    return chosen


def resolve_btc_symbol():
    try:
        ensure_markets_loaded()
        markets = exchange.markets or {}
        symbols = list(markets.keys())
        for exact in ("BTC-USD", "BTC/USD", "BTC/USDC:USDC", "BTC-USDC"):
            for s in symbols:
                if s.upper() == exact:
                    return _replace_symbol_in_state((BTC_SYMBOL_KEY,), s, "BTC-USD", f"exact {exact}")
        btc_perp_usdc = [
            s for s in symbols
            if "BTC" in s.upper()
            and ("USDC" in s.upper() or "USD" in s.upper())
            and ((markets.get(s) or {}).get("swap") is True or ":" in s or "-" in s)
        ]
        if btc_perp_usdc:
            return _replace_symbol_in_state((BTC_SYMBOL_KEY,), btc_perp_usdc[0], "BTC-USD", "BTC USD/USDC")
        return BTC_SYMBOL_KEY
    except Exception as e:
        msg = f"⚠️ Impossible de résoudre le symbole BTC-USD : {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return BTC_SYMBOL_KEY


def resolve_gold_symbol():
    try:
        ensure_markets_loaded()
        markets = exchange.markets or {}
        symbols = list(markets.keys())
        for exact in ("GOLD-USD", "GOLD-USDC", "GOLD/USDC:USDC", "GOLD/USD", "XYZ-GOLD/USDC:USDC", "XAU/USDC:USDC"):
            for s in symbols:
                if s.upper() == exact:
                    return _replace_symbol_in_state((GOLD_SYMBOL_KEY,), s, "GOLD-USD", f"exact {exact}")
        gold_candidates = [
            s for s in symbols
            if any(k in s.upper() for k in ("GOLD", "XAU", "PAXG", "XAUT"))
        ]
        if not gold_candidates:
            msg = "ℹ️ Aucun symbole GOLD-USD trouvé sur Hyperliquid."
            print(msg, flush=True)
            log_event(msg, is_trade=False)
            return None
        perp_usd = [
            s for s in gold_candidates
            if ("USDC" in s.upper() or "USD" in s.upper())
            and ((markets.get(s) or {}).get("swap") is True or ":" in s or "-" in s)
        ]
        chosen = perp_usd[0] if perp_usd else gold_candidates[0]
        return _replace_symbol_in_state((GOLD_SYMBOL_KEY,), chosen, "GOLD-USD", "GOLD-USD")
    except Exception as e:
        msg = f"⚠️ Impossible de résoudre le symbole GOLD-USD : {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return None


def resolve_symbol_for_asset_mode(asset_mode: str, preferred_coin: str | None = None, now_utc: pd.Timestamp | None = None) -> str | None:
    coin_ref = str(preferred_coin or "").strip().upper()
    if is_btc_coin(coin_ref):
        with state_lock:
            for s, c in PAIR_CONFIGS.items():
                if c.asset_class == "major":
                    return s
        return resolve_btc_symbol()
    if is_gold_coin(coin_ref):
        with state_lock:
            for s, c in PAIR_CONFIGS.items():
                if c.asset_class == "gold":
                    return s
        return resolve_gold_symbol()
    return None


def resolve_symbol_for_coin(coin: str, dex: str = "") -> str | None:
    """Symbole ccxt du coin exact détenu par le trader (PAXG -> PAXG/USDC:USDC).

    Évite de copier un trader PAXG sur XYZ-GOLD (instrument différent).
    """
    raw = str(coin or "").strip().upper()
    if not raw:
        return None
    base = normalize_coin(raw)
    dex_name = str(dex or "").strip().lower()
    if ":" in raw:
        dex_name = raw.split(":")[0].lower() or dex_name
    candidates = []
    if dex_name:
        candidates.append(f"{dex_name.upper()}-{base}/USDC:USDC")
    candidates.append(f"{base}/USDC:USDC")
    with state_lock:
        for cand in candidates:
            if cand in PAIR_CONFIGS:
                return cand
    try:
        ensure_markets_loaded()
        markets = exchange.markets or {}
    except Exception:
        markets = {}
    for cand in candidates:
        if cand in markets:
            return cand
    return candidates[0] if candidates else None


def ensure_copy_pair_config(symbol: str, coin: str) -> ScalpingPairConfig | None:
    """Config de paire pour un symbole copié non configuré au démarrage.

    Clone les paramètres de la classe d'actif (or/BTC) avec le bon symbole.
    """
    with state_lock:
        existing = PAIR_CONFIGS.get(symbol)
        if existing:
            return existing
    asset_class = "major" if is_btc_coin(coin) else "gold"
    cfg = _make_pair_cfg(
        symbol=symbol,
        asset_class=asset_class,
        base_tf=SCALP_BASE_TF,
        htf_tf=SCALP_HTF_TF,
        atr_sl_mult=DEFAULT_ATR_SL_MULT,
        atr_tp_mult=DEFAULT_ATR_TP_MULT,
        trailing_dist_mult=DEFAULT_TRAILING_DIST_MULT,
        fee_buffer_pct=0.0018 if asset_class == "gold" else 0.0014,
        cooldown_bars=DEFAULT_COOLDOWN_BARS,
        max_hold_bars=DEFAULT_MAX_HOLD_BARS,
        utc_start_hour=0,
        utc_end_hour=24,
        min_hold_bars=0,
        target_notional=GOLD_NOTIONAL if asset_class == "gold" else BTC_NOTIONAL,
        min_notional=15.0,
        slippage_pct=0.00045 if asset_class == "gold" else 0.00025,
        enabled=True,
    )
    with state_lock:
        PAIR_CONFIGS[symbol] = cfg
    return cfg


def get_free_and_total_usdc():
    if DRY_RUN:
        with state_lock:
            used_dry = sum(p.get("margin_used", 0.0) for p in dry_run_positions.values())
            equity_dry = DRY_RUN_BALANCE_USDC + dry_realized_total_usdc
        free_dry = max(0.0, equity_dry - used_dry)
        return free_dry, equity_dry
    if not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        msg = "⚠️ HYPERLIQUID_PRIVATE_KEY ou HYPERLIQUID_WALLET_ADDRESS manquant dans les variables d'environnement."
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return 0.0, None
    try:
        ensure_markets_loaded()
        balance = call_with_429_retry(exchange.fetch_balance)
        usdc_info = balance.get("USDC") or {}
        free = float(usdc_info.get("free") or 0.0)
        # Capital de référence = équité du compte perp (libre + marge
        # utilisée), JAMAIS le "total" USDC de ccxt : sur un compte
        # unifié Hyperliquid, ce total agrège aussi le spot. Le
        # 2026-12-16, un total agrégé (~181 USDC spot+perp contre
        # 36,38 perp) a gonflé le notionnel de risque des copies or
        # à 363 USDC (risque réel 5 % du capital perp au lieu de 1 %)
        # et dilué le stop journalier en %.
        used = float(usdc_info.get("used") or 0.0)
        total = free + used
        return free, total
    except Exception as e:
        msg = f"⚠️ Impossible de récupérer le solde USDC: {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return 0.0, None


def set_initial_leverage(symbol, leverage):
    if DRY_RUN:
        return True
    try:
        ensure_markets_loaded()
        if symbol not in exchange.markets:
            return False
        market = exchange.market(symbol)
        if market.get("spot") is True or (":" not in symbol and "-" not in symbol):
            return True
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}
        try:
            call_with_429_retry(exchange.set_leverage, leverage, symbol, params=params)
        except TypeError:
            try:
                call_with_429_retry(exchange.set_leverage, leverage, symbol)
            except TypeError:
                call_with_429_retry(exchange.set_leverage, symbol, leverage)
        msg = f"⚙️ Levier max réglé à {leverage}x sur {symbol}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return True
    except Exception as e:
        msg = f"⚠️ Échec réglage levier {leverage}x sur {symbol}: {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        send_telegram_message(msg)
        return False


def get_current_price(symbol, fallback_price, fetch_ticker_allowed=True):
    if not fetch_ticker_allowed or not USE_TICKER_ON_OPEN_POS or DRY_RUN or not _has_market(symbol):
        return float(fallback_price)
    try:
        ticker = call_with_429_retry(exchange.fetch_ticker, symbol, max_retries=2, base_delay=3.0)
        last_price = ticker.get("last") or ticker.get("close")
        if last_price is not None and float(last_price) > 0:
            return float(last_price)
    except Exception:
        pass
    return float(fallback_price)


def wilders_rsi(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def calculate_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def calculate_adx(df: pd.DataFrame, atr: pd.Series, period: int = ADX_PERIOD) -> pd.Series:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up > down) & (up > 0)] = up[(up > down) & (up > 0)]
    minus_dm[(down > up) & (down > 0)] = down[(down > up) & (down > 0)]

    atr_safe = atr.replace(0, np.nan)
    plus_di = 100.0 * (plus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_safe)
    minus_di = 100.0 * (minus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_safe)

    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = ((plus_di - minus_di).abs() / di_sum) * 100.0
    return dx.ewm(alpha=1.0 / period, adjust=False).mean().fillna(0.0)


def align_htf_bias_to_base(df_base: pd.DataFrame, df_htf: pd.DataFrame, htf_ema_period: int) -> tuple[pd.Series, pd.Series]:
    htf = df_htf.copy()
    span_htf = min(htf_ema_period, max(5, len(htf)))
    htf["HTF_EMA"] = htf["close"].ewm(span=span_htf, adjust=False).mean()
    htf["HTF_BULL"] = (htf["close"] >= htf["HTF_EMA"] * 0.998).astype(float)
    htf["HTF_BEAR"] = (htf["close"] <= htf["HTF_EMA"] * 1.002).astype(float)

    base_idx = pd.DatetimeIndex(pd.to_datetime(df_base["timestamp"], unit="ms", utc=True))
    htf_idx = pd.DatetimeIndex(pd.to_datetime(htf["timestamp"], unit="ms", utc=True))

    bull_series = pd.Series(htf["HTF_BULL"].values, index=htf_idx)
    bull_series = bull_series[~bull_series.index.duplicated(keep="last")].sort_index()

    bear_series = pd.Series(htf["HTF_BEAR"].values, index=htf_idx)
    bear_series = bear_series[~bear_series.index.duplicated(keep="last")].sort_index()

    combined_idx = base_idx.union(htf_idx).sort_values()

    aligned_bull = bull_series.reindex(combined_idx).ffill().reindex(base_idx).shift(1).bfill().fillna(0.5).reset_index(drop=True)
    aligned_bear = bear_series.reindex(combined_idx).ffill().reindex(base_idx).shift(1).bfill().fillna(0.5).reset_index(drop=True)
    return aligned_bull, aligned_bear


def compute_scalping_indicators(df_base: pd.DataFrame, df_htf: pd.DataFrame, cfg: ScalpingPairConfig) -> pd.DataFrame:
    df = df_base.copy()
    df["EMA_9"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["EMA_21"] = df["close"].ewm(span=EMA_MEDIUM, adjust=False).mean()
    df["EMA_50"] = df["close"].ewm(span=EMA_SLOW, adjust=False).mean()

    df["RSI_7"] = wilders_rsi(df["close"], RSI_PERIOD)
    df["ATR_14"] = calculate_atr(df, ATR_PERIOD)
    df["ADX_14"] = calculate_adx(df, df["ATR_14"], ADX_PERIOD)

    df["VOL_SMA"] = df["volume"].rolling(window=VOL_SMA_PERIOD, min_periods=1).mean()
    df["VOL_RATIO"] = df["volume"] / df["VOL_SMA"].replace(0, np.nan)

    htf_bull_safe, htf_bear_safe = align_htf_bias_to_base(df, df_htf, cfg.htf_ema_period)
    df["HTF_BULL_SAFE"] = htf_bull_safe
    df["HTF_BEAR_SAFE"] = htf_bear_safe

    trend_ok = df["ADX_14"] >= MIN_ADX_ENTRY

    if SOFT_ENTRY_MODE:
        long_cond = (
            trend_ok
            & (df["HTF_BULL_SAFE"] >= 0.5)
            & (df["EMA_9"] >= df["EMA_21"] * 0.9995)
            & (df["close"] >= df["EMA_9"] * 0.9985)
            & (df["RSI_7"].between(34.0, 72.0))
        )
        short_cond = (
            trend_ok
            & (df["HTF_BEAR_SAFE"] >= 0.5)
            & (df["EMA_9"] <= df["EMA_21"] * 1.0005)
            & (df["close"] <= df["EMA_9"] * 1.0015)
            & (df["RSI_7"].between(28.0, 66.0))
        )
        df["LONG_SETUP"] = long_cond & (~short_cond | (df["EMA_9"] >= df["EMA_21"]))
        df["SHORT_SETUP"] = short_cond & (~df["LONG_SETUP"])
    else:
        long_cond = (
            trend_ok
            & (df["HTF_BULL_SAFE"] == 1.0)
            & (df["EMA_9"] > df["EMA_21"])
            & (df["EMA_21"] >= df["EMA_50"])
            & (df["close"] >= df["open"])
            & (df["RSI_7"].between(40.0, 68.0))
        )
        short_cond = (
            trend_ok
            & (df["HTF_BEAR_SAFE"] == 1.0)
            & (df["EMA_9"] < df["EMA_21"])
            & (df["EMA_21"] <= df["EMA_50"])
            & (df["close"] < df["open"])
            & (df["RSI_7"].between(32.0, 60.0))
        )
        df["LONG_SETUP"] = long_cond
        df["SHORT_SETUP"] = short_cond

    return df


def compute_real_pnl_usdc(pos, current_price, leverage=1):
    contracts = float(pos.get("contracts") or 0.0)
    entry = float(pos.get("entry_price") or 0.0)
    side = pos.get("side", "long")
    if contracts <= 0 or entry <= 0:
        return 0.0, 0.0

    notional = contracts * entry
    eff_lev = max(float(leverage or 1.0), 1.0)
    margin = notional / eff_lev

    if side == "long":
        pnl_usdc = (current_price - entry) * contracts
    else:
        pnl_usdc = (entry - current_price) * contracts
    pnl_pct = (pnl_usdc / margin) if margin > 0 else 0.0
    return pnl_pct, pnl_usdc


def compute_notional_net_pnl(pos, pnl_usdc: float, cfg: ScalpingPairConfig):
    contracts = float(pos.get("contracts") or 0.0)
    entry = float(pos.get("entry_price") or 0.0)
    notional = float(pos.get("notional") or 0.0)
    if notional <= 0 and contracts > 0 and entry > 0:
        notional = contracts * entry
    roundtrip_cost_ratio = roundtrip_cost_pct(cfg)
    est_roundtrip_fees_usdc = estimate_roundtrip_fees_usdc(pos, cfg)
    notional_pnl_pct = (pnl_usdc / notional) if notional > 0 else 0.0
    net_notional_pnl_pct = notional_pnl_pct - roundtrip_cost_ratio
    net_pnl_usdc = pnl_usdc - est_roundtrip_fees_usdc
    return notional_pnl_pct, net_notional_pnl_pct, net_pnl_usdc, roundtrip_cost_ratio, est_roundtrip_fees_usdc


def _close_fill_id(tr) -> str:
    """Identifiant d'un fill, même convention que sync_external_closures."""
    return str(tr.get("id") or tr.get("order") or tr.get("timestamp") or "")


def fetch_real_close_fill(symbol, fallback_pnl):
    """Comme fetch_real_close_pnl, plus l'id du fill de clôture trouvé.

    L'id permet de marquer le fill comme vu (seen_trade_ids) quand le bot
    ferme lui-même un trade : sans cela, sync_external_closures le
    ré-agrège au trade suivant (défaut du 2026-12-17).
    Retourne (net, frais_clôture, fill_id, prix_sortie, ts_ms) ; fill_id
    vaut "" si aucun fill de clôture réel n'a été trouvé (repli sur
    fallback_pnl). Le prix et l'heure du fill alimentent le journal
    (raison de sortie réelle, heure de clôture exchange).
    """
    if DRY_RUN or not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        return fallback_pnl, 0.0, "", 0.0, 0
    try:
        time.sleep(0.6)
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}
        try:
            trades = call_with_429_retry(
                exchange.fetch_my_trades,
                symbol,
                limit=5,
                params=params,
                max_retries=1,
                base_delay=2.0,
            )
        except TypeError:
            trades = call_with_429_retry(
                exchange.fetch_my_trades,
                symbol,
                limit=5,
                max_retries=1,
                base_delay=2.0,
            )
        if not trades:
            return fallback_pnl, 0.0, "", 0.0, 0

        for tr in reversed(trades):
            info = tr.get("info") or {}
            direction = str(info.get("dir") or tr.get("dir") or "").lower()
            if "open" in direction:
                continue
            closed_pnl_raw = tr.get("realizedPnl")
            if closed_pnl_raw is None:
                closed_pnl_raw = info.get("closedPnl")
            if closed_pnl_raw is None:
                closed_pnl_raw = info.get("realizedPnl")
            if closed_pnl_raw is None:
                continue
            fee_cost = 0.0
            fee_obj = tr.get("fee") or {}
            if fee_obj.get("cost") is not None:
                fee_cost = abs(float(fee_obj.get("cost") or 0.0))
            net = float(closed_pnl_raw) - fee_cost
            return (
                net,
                fee_cost,
                _close_fill_id(tr),
                float(tr.get("price") or info.get("px") or 0.0),
                _ts_to_ms(tr.get("timestamp")),
            )

        return fallback_pnl, 0.0, "", 0.0, 0
    except Exception as e:
        print(f"⚠️ Impossible de récupérer closedPnl réel sur {symbol}: {e}", flush=True)
        return fallback_pnl, 0.0, "", 0.0, 0


def fetch_real_close_pnl(symbol, fallback_pnl):
    net, fee_cost, _fill_id, _price, _ts = fetch_real_close_fill(symbol, fallback_pnl)
    return net, fee_cost



def _funding_net_since(symbol: str, since_ms: int) -> float:
    """Funding net reçu (positif) ou payé (négatif) depuis since_ms.

    Hyperliquid débite/crédite le funding toutes les heures ; closedPnl
    ne l'inclut pas. Sans cet ajustement, le journal en R surestime les
    trades longs en durée. Échec réseau = 0.0 (jamais bloquant).
    """
    try:
        fetch = getattr(exchange, "fetch_funding_history", None)
        if not callable(fetch) or since_ms <= 0:
            return 0.0
        entries = call_with_429_retry(fetch, symbol, since=since_ms, limit=100, max_retries=1, base_delay=2.0)
        total = 0.0
        for e in entries or []:
            info = e.get("info") or {}
            raw = info.get("usdc")
            if raw is None:
                raw = e.get("amount")
            try:
                total += float(raw or 0.0)
            except (TypeError, ValueError):
                continue
        return total
    except Exception as exc:
        print(f"⚠️ Funding non récupéré sur {symbol}: {exc}", flush=True)
        return 0.0


def _entry_fees_since(symbol: str, since_ms: int, until_ms: int) -> float:
    """Frais d'ouverture (fills 'open') entre since_ms et until_ms."""
    try:
        if since_ms <= 0:
            return 0.0
        trades = call_with_429_retry(
            exchange.fetch_my_trades, symbol, since=since_ms, limit=50, max_retries=1, base_delay=2.0
        )
        total = 0.0
        for tr in trades or []:
            ts = int(tr.get("timestamp") or 0)
            if ts < since_ms or (until_ms and ts > until_ms):
                continue
            info = tr.get("info") or {}
            direction = str(info.get("dir") or tr.get("dir") or "").lower()
            if "open" not in direction:
                continue
            fee_obj = tr.get("fee") or {}
            if fee_obj.get("cost") is not None:
                total += abs(float(fee_obj.get("cost") or 0.0))
        return total
    except Exception as exc:
        print(f"⚠️ Frais d'ouverture non récupérés sur {symbol}: {exc}", flush=True)
        return 0.0


def net_pnl_with_costs(gross_net: float, entry_fees: float, funding_net: float) -> float:
    """PnL net complet : closedPnl - frais clôture (déjà déduits) - frais
    d'ouverture + funding net reçu."""
    return float(gross_net) - abs(float(entry_fees or 0.0)) + float(funding_net or 0.0)


def _ts_to_ms(ts) -> int:
    """Convertit un timestamp (s ou ms) en millisecondes epoch.

    entry_bar_ts est déjà en ms (bougies ccxt, now_bar_ts) : le multiplier
    encore par 1000 envoyait _entry_fees_since/_funding_net_since dans le
    futur, d'où des frais d'entrée et un funding toujours à 0 dans le
    journal. Même seuil que elapsed_bars_between (> 10^11 = déjà en ms).
    """
    try:
        value = float(ts or 0)
    except (TypeError, ValueError):
        return 0
    if value <= 0:
        return 0
    return int(value) if value > 10**11 else int(value * 1000)


def _record_closed_trade(symbol, net_usdc, entry_fees, funding_net, jmeta, now_sec=None, exit_price=None, fill_ts_ms=None):
    """Comptabilise un trade clos : compteurs du jour + ligne de journal.

    Chemin unique partagé par sync_external_closures (clôtures exchange :
    stop/TP) et close_position (clôtures décidées par le bot, chemin pro).
    Avant ce partage, un trade pro fermé par le bot n'était pas journalisé
    et son fill, non marqué vu, était ré-agrégé au trade suivant par la
    sync (défaut du 2026-12-17). Ne pas appeler sous state_lock : cette
    fonction le prend elle-même. Retourne le R multiple du trade.
    """
    global daily_losses, consecutive_losses, daily_realized_pnl_usdc

    if now_sec is None:
        now_sec = time.time()
    jmeta = jmeta or {}
    with state_lock:
        last_close_epoch_sec[symbol] = max(float(last_close_epoch_sec.get(symbol) or 0.0), now_sec)
        daily_realized_pnl_usdc += float(net_usdc)
        if net_usdc < 0:
            daily_losses += 1
            consecutive_losses += 1
        elif net_usdc > 0:
            consecutive_losses = 0
        # Journal de trades (stratégie v2) : résultat en R et
        # raison de sortie, pour les bilans mesurés.
        jsource = str(jmeta.get("source") or "scalping")
        jrisk = float(
            jmeta.get("pro_risk_usdc")
            or jmeta.get("oco_risk_usdc")
            or jmeta.get("copy_risk_usdc")
            or 0.0
        )
        jr = compute_r_multiple(float(net_usdc), jrisk) if jrisk > 0 else 0.0
        if jsource == "pro":
            # Raison d'après le prix réel du fill quand il est connu :
            # la déduction par le R net étiquette « TP » une sortie
            # trailing dès que le R est surestimé (défaut du 19/12/2026).
            jreason = exit_reason_from_fill(
                str(jmeta.get("side") or ""),
                float(jmeta.get("entry_price") or 0.0),
                float(exit_price or 0.0),
                tp_price=float(jmeta.get("tp_price") or 0.0),
                sl_price=float(jmeta.get("last_synced_sl") or 0.0),
                initial_sl_price=float(jmeta.get("initial_sl_price") or 0.0),
                peak_r=float(jmeta.get("pro_peak_r") or 0.0),
                net_r=jr,
            )
        elif jsource == "us_open_oco":
            # Raison explicite (sortie horaire) ou déduite du prix du fill
            # par rapport aux niveaux planifiés (SL bord opposé / TP 2R).
            jreason = str(jmeta.get("oco_exit_reason") or "")
            if not jreason:
                _exit_px = float(exit_price or 0.0)
                _tp_px = float(jmeta.get("tp_price") or 0.0)
                _sl_px = float(jmeta.get("initial_sl_price") or 0.0)
                _side = str(jmeta.get("side") or "")
                if _exit_px > 0 and _tp_px > 0 and (
                    (_side == "long" and _exit_px >= _tp_px * 0.999)
                    or (_side == "short" and _exit_px <= _tp_px * 1.001)
                ):
                    jreason = "OCO_TP"
                elif _exit_px > 0 and _sl_px > 0 and (
                    (_side == "long" and _exit_px <= _sl_px * 1.001)
                    or (_side == "short" and _exit_px >= _sl_px * 0.999)
                ):
                    jreason = "OCO_SL"
                else:
                    jreason = "OCO_EXIT"
        elif jsource == "copy":
            jreason = "COPY_SL" if net_usdc < 0 else "COPY_EXIT"
        elif jsource == "external":
            jreason = "EXTERNAL"
        else:
            jreason = "SL" if net_usdc < 0 else "EXIT"
        # Heure du fill réel quand elle est connue : le journal doit
        # porter l'heure de clôture exchange, pas l'heure de lecture.
        jts = int(fill_ts_ms // 1000) if fill_ts_ms else int(now_sec)
        trade_journal.append({
            "ts": jts,
            "symbol": symbol,
            "source": jsource,
            "side": str(jmeta.get("side") or ""),
            "entry_price": float(jmeta.get("entry_price") or 0.0),
            "exit_price": round(float(exit_price), 2) if exit_price else None,
            "net_usdc": round(float(net_usdc), 4),
            "entry_fees_usdc": round(float(entry_fees), 4),
            "funding_usdc": round(float(funding_net), 4),
            "risk_usdc": round(jrisk, 4),
            "r_multiple": round(jr, 3),
            "peak_r": round(float(jmeta.get("pro_peak_r") or 0.0), 3),
            "exit_reason": jreason,
        })
        del trade_journal[:-100]
        print(
            f"[JOURNAL] {symbol} {jsource} {jmeta.get('side')} net {float(net_usdc):+.2f}$ "
            f"({jr:+.2f}R) sortie {jreason}",
            flush=True,
        )
        # Garde anti-re-entrée : un stop pro perdant exige un
        # signal complet nouveau dans le même sens.
        if jsource == "pro" and net_usdc < 0 and jmeta.get("side") in ("long", "short"):
            pro_rearm_state[symbol] = rearm_on_stop(
                pro_rearm_state.get(symbol), str(jmeta["side"]), int(now_sec * 1000)
            )
        # Anti-re-copie : une position de trader déjà stoppée
        # en copie ne sera jamais re-copiée.
        if jsource == "copy" and net_usdc < 0:
            stopped_copy_positions.append({
                "trader": str(jmeta.get("copy_trader_address") or ""),
                "coin": str(jmeta.get("copy_coin") or ""),
                "side": str(jmeta.get("side") or ""),
                "entry_price": float(jmeta.get("entry_price") or 0.0),
            })
            del stopped_copy_positions[:-50]
    return jr


def parse_raw_position(pos):
    contracts = abs(float(pos.get("contracts") or 0.0))
    if contracts <= 0:
        return None
    raw_side = (pos.get("side") or "").lower()
    if raw_side in ("long", "short"):
        side = raw_side
    else:
        side = "long" if float(pos.get("contracts") or 0.0) > 0 else "short"
    entry_price = float(pos.get("entryPrice") or pos.get("markPrice") or 0.0)
    if entry_price <= 0:
        return None
    upnl_raw = pos.get("unrealizedPnl")
    upnl_val = float(upnl_raw) if upnl_raw is not None else None
    notional_raw = pos.get("notional")
    notional_val = abs(float(notional_raw)) if notional_raw is not None else (contracts * entry_price)
    return {
        "side": side,
        "contracts": contracts,
        "entry_price": entry_price,
        "notional": notional_val,
        "unrealized_pnl": upnl_val,
    }


def sync_external_closures(missing_symbols: list[str]):
    global daily_losses, consecutive_losses, daily_realized_pnl_usdc

    if DRY_RUN or not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS or not missing_symbols:
        return

    now_sec = time.time()
    for sym in missing_symbols:
        try:
            if not hasattr(exchange, "fetch_my_trades"):
                continue
            dex_key = _dex_key_for_symbol(sym)
            params = {"dex": dex_key} if dex_key else {}
            try:
                trades = call_with_429_retry(
                    exchange.fetch_my_trades,
                    sym,
                    since=max(0, loop_start_ts_ms - 86400_000),
                    limit=20,
                    params=params,
                    max_retries=1,
                    base_delay=2.0,
                )
            except TypeError:
                trades = call_with_429_retry(
                    exchange.fetch_my_trades,
                    sym,
                    limit=20,
                    max_retries=1,
                    base_delay=2.0,
                )

            # Un fill de clôture = une ligne de journal. L'ancien code
            # additionnait tous les fills non vus en un seul PnL rattaché
            # au méta de la position courante : après le redéploiement du
            # 19/12/2026 (état brainbot neuf, seen_trade_ids vide), les
            # clôtures T4/T5/T6 de la veille ont été sommées à T7
            # (+9,42R journalisé pour +2,26R réel). Les fills antérieurs
            # au jour de l'entrée de la position en attente (ou au jour
            # courant sans méta) sont marqués vus sans toucher ni les
            # compteurs ni le journal.
            close_fills = []
            for tr in trades or []:
                tid = _close_fill_id(tr)
                if not tid:
                    continue
                with state_lock:
                    if tid in seen_trade_ids:
                        continue
                    seen_trade_ids.add(tid)

                info = tr.get("info") or {}
                direction = str(info.get("dir") or tr.get("dir") or "").lower()
                if "open" in direction:
                    continue
                if "close" not in direction and "liquidation" not in direction and "settle" not in direction:
                    if "dir" in info or "dir" in tr:
                        continue

                closed_pnl_raw = tr.get("realizedPnl")
                if closed_pnl_raw is None:
                    closed_pnl_raw = info.get("closedPnl")
                if closed_pnl_raw is None:
                    closed_pnl_raw = info.get("realizedPnl")
                if closed_pnl_raw is None:
                    continue

                fee_cost = 0.0
                fee_obj = tr.get("fee") or {}
                if fee_obj.get("cost") is not None:
                    fee_cost = abs(float(fee_obj.get("cost") or 0.0))

                close_fills.append({
                    "tid": tid,
                    "ts_ms": _ts_to_ms(tr.get("timestamp")),
                    "net": float(closed_pnl_raw) - fee_cost,
                    "price": float(tr.get("price") or info.get("px") or 0.0),
                    "side": str(tr.get("side") or info.get("side") or "").lower(),
                })

            if not close_fills:
                continue
            close_fills.sort(key=lambda f: f["ts_ms"])

            with state_lock:
                jmeta_pending = _journal_pending_meta.get(sym) or {}
            entry_ms = _ts_to_ms(jmeta_pending.get("entry_bar_ts"))
            if entry_ms:
                ref_day_start_ms = int(
                    pd.Timestamp(entry_ms, unit="ms", tz="UTC").normalize().timestamp() * 1000
                )
            else:
                ref_day_start_ms = int(
                    pd.Timestamp.now("UTC").normalize().timestamp() * 1000
                )
            meta_consumed = False
            recorded_any = False
            for fill in close_fills:
                if fill["ts_ms"] and fill["ts_ms"] < ref_day_start_ms:
                    print(
                        f"[JOURNAL] {sym} fill {fill['tid']} antérieur au jour "
                        f"de référence : marqué vu, hors compteurs et journal.",
                        flush=True,
                    )
                    continue
                is_meta_fill = (
                    not meta_consumed
                    and bool(jmeta_pending)
                    and (not entry_ms or not fill["ts_ms"] or fill["ts_ms"] >= entry_ms)
                )
                if is_meta_fill:
                    # PnL net complet : frais d'ouverture et funding depuis
                    # l'entrée (closedPnl ne couvre ni l'un ni l'autre).
                    _entry_fees = _entry_fees_since(sym, entry_ms - 120000, entry_ms + 600000) if entry_ms else 0.0
                    _funding_net = _funding_net_since(sym, entry_ms) if entry_ms else 0.0
                    net = net_pnl_with_costs(fill["net"], _entry_fees, _funding_net)
                    with state_lock:
                        jmeta = _journal_pending_meta.pop(sym, {}) or {}
                    meta_consumed = True
                    _record_closed_trade(
                        sym, net, _entry_fees, _funding_net, jmeta,
                        now_sec=now_sec, exit_price=fill["price"] or None,
                        fill_ts_ms=fill["ts_ms"] or None,
                    )
                else:
                    # Clôture du jour sans méta de position (ex. fill
                    # orphelin après redéploiement) : journalisée pour
                    # elle-même, risque inconnu donc R à 0, jamais
                    # sommée au trade suivant.
                    _record_closed_trade(
                        sym, fill["net"], 0.0, 0.0,
                        {"source": "external", "side": fill["side"]},
                        now_sec=now_sec, exit_price=fill["price"] or None,
                        fill_ts_ms=fill["ts_ms"] or None,
                    )
                recorded_any = True
            if recorded_any or close_fills:
                save_daily_state()
        except Exception as e:
            print(f"⚠️ Note: sync clôture externe impossible sur {sym}: {e}", flush=True)


def fetch_positions_snapshot():
    if DRY_RUN:
        with state_lock:
            snap = {sym: {**p} for sym, p in dry_run_positions.items()}
            meta_changed = False
            now_sec = time.time()
            for sym in list(active_position_meta.keys()):
                if sym not in snap:
                    prev_m = active_position_meta.pop(sym, None)
                    copy_opened_symbols.discard(sym)
                    if prev_m and prev_m.get("side") in ("long", "short"):
                        last_closed_side[sym] = prev_m["side"]
                    last_close_epoch_sec[sym] = now_sec
                    meta_changed = True
            if meta_changed:
                save_daily_state()
            return snap
    if not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        return {}
    with state_lock:
        current_symbols = list(cryptos) + list(copy_opened_symbols)
    perp_symbols = [s for s in dict.fromkeys(current_symbols) if s and not is_spot_symbol(s)]
    if not perp_symbols:
        return {}

    groups = {}
    for sym in perp_symbols:
        groups.setdefault(_dex_key_for_symbol(sym), []).append(sym)

    snap = {}
    try:
        ensure_markets_loaded()
        for idx, (dex_key, syms) in enumerate(groups.items()):
            if idx > 0:
                time.sleep(0.4)
            params = {"dex": dex_key} if dex_key else {}
            positions = call_with_429_retry(
                exchange.fetch_positions,
                syms,
                params=params,
                max_retries=2,
                base_delay=4.0,
            )
            for pos in positions:
                sym = pos.get("symbol")
                parsed = parse_raw_position(pos)
                if sym and parsed:
                    snap[sym] = parsed

        missing_tracked = []
        now_sec = time.time()
        with state_lock:
            # Symbole revu sur l'exchange : compteur de disparition remis à zéro.
            for sym in list(missing_position_confirmations.keys()):
                if sym in snap:
                    missing_position_confirmations.pop(sym, None)
            for sym in list(active_position_meta.keys()):
                if sym not in snap:
                    # Fail-closed : un snapshot vide isolé ne prouve pas une
                    # clôture (glitch API possible). Meta et protections
                    # conservées tant que la disparition n'est pas confirmée
                    # sur MISSING_POSITION_CONFIRMATIONS_REQUIRED snapshots
                    # consécutifs.
                    count = int(missing_position_confirmations.get(sym) or 0) + 1
                    missing_position_confirmations[sym] = count
                    if count < MISSING_POSITION_CONFIRMATIONS_REQUIRED:
                        print(
                            f"⚠️ {sym} absent du snapshot positions "
                            f"({count}/{MISSING_POSITION_CONFIRMATIONS_REQUIRED}) : "
                            "meta et protections conservées, aucune annulation",
                            flush=True,
                        )
                        continue
                    missing_position_confirmations.pop(sym, None)
                    prev_m = active_position_meta.pop(sym, None)
                    copy_opened_symbols.discard(sym)
                    if prev_m and prev_m.get("side") in ("long", "short"):
                        last_closed_side[sym] = prev_m["side"]
                    if prev_m:
                        # Conservé pour le journal de trades (sync_external_closures).
                        _journal_pending_meta[sym] = dict(prev_m)
                    last_close_epoch_sec[sym] = now_sec
                    missing_tracked.append(sym)

        if missing_tracked:
            for m_sym in missing_tracked:
                cancel_open_orders_for_symbol(m_sym)
            sync_external_closures(missing_tracked)
        save_daily_state()

        return snap
    except Exception as e:
        # Fail-closed : None signale l'échec de lecture. Retourner un
        # snapshot vide/partial faisait croire au bot qu'il était flat et
        # laissait passer une 2e entrée sur la position existante
        # (renforcement BTC du 2026-12-23 14:02).
        msg = f"Erreur récupération positions (snapshot): {e} — entrées suspendues ce cycle"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return None


def estimate_used_margin_usdc(positions_snapshot: dict) -> float:
    total_margin = 0.0
    for sym, pos in (positions_snapshot or {}).items():
        if DRY_RUN and "margin_used" in pos:
            total_margin += float(pos.get("margin_used") or 0.0)
            continue
        notional = float(pos.get("notional") or 0.0)
        if notional <= 0:
            notional = float(pos.get("contracts") or 0.0) * float(pos.get("entry_price") or 0.0)
        cfg = PAIR_CONFIGS.get(sym)
        lev = max(float(get_max_leverage_for_symbol(sym, cfg)), 1.0)
        total_margin += notional / lev
    return total_margin


def fetch_open_position_checked(symbol):
    """Lecture fraîche d'une position, fail-closed.

    Retourne (position_ou_None, lecture_ok). Contrairement à
    get_open_position, un échec de lecture est distingué d'une absence
    de position : l'appelant doit refuser l'entrée si lecture_ok est False.
    """
    if DRY_RUN:
        with state_lock:
            dry_pos = dry_run_positions.get(symbol)
        return (dict(dry_pos) if dry_pos else None), True
    if is_spot_symbol(symbol):
        return None, True
    try:
        ensure_markets_loaded()
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}
        positions = call_with_429_retry(
            exchange.fetch_positions,
            [symbol],
            params=params,
            max_retries=2,
            base_delay=4.0,
        )
        for pos in positions:
            parsed = parse_raw_position(pos)
            if parsed:
                return parsed, True
        return None, True
    except Exception as e:
        msg = f"Erreur re-contrôle position {symbol}: {e} — entrée refusée (fail-closed)"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return None, False


def get_open_position(symbol, current_price=None, snapshot=None, leverage=1):
    if DRY_RUN:
        with state_lock:
            dry_pos = dry_run_positions.get(symbol)
            dry_copy = dict(dry_pos) if dry_pos else None
        if not dry_copy:
            return None
        px = float(current_price) if current_price else float(dry_copy["entry_price"])
        pnl_pct, pnl_usdc = compute_real_pnl_usdc(dry_copy, px, leverage=leverage)
        return {**dry_copy, "pnl_pct": pnl_pct, "pnl_usdc": pnl_usdc}

    if is_spot_symbol(symbol):
        return None

    if snapshot is not None:
        base_pos = snapshot.get(symbol)
        if not base_pos:
            return None
        px = float(current_price) if current_price else float(base_pos["entry_price"])
        pnl_pct, pnl_usdc = compute_real_pnl_usdc(base_pos, px, leverage=leverage)
        return {**base_pos, "pnl_pct": pnl_pct, "pnl_usdc": pnl_usdc}

    try:
        ensure_markets_loaded()
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}
        positions = call_with_429_retry(
            exchange.fetch_positions,
            [symbol],
            params=params,
            max_retries=2,
            base_delay=4.0,
        )
        for pos in positions:
            parsed = parse_raw_position(pos)
            if parsed:
                px = float(current_price) if current_price else float(pos.get("markPrice") or parsed["entry_price"])
                pnl_pct, pnl_usdc = compute_real_pnl_usdc(parsed, px, leverage=leverage)
                parsed["pnl_pct"] = pnl_pct
                parsed["pnl_usdc"] = pnl_usdc
                return parsed
    except Exception as e:
        msg = f"Erreur récupération position {symbol}: {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
    return None


def cancel_open_orders_for_symbol(symbol) -> bool:
    all_cancelled = True
    try:
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}
        try:
            open_orders = call_with_429_retry(exchange.fetch_open_orders, symbol, params=params, max_retries=2, base_delay=3.0)
        except TypeError:
            open_orders = call_with_429_retry(exchange.fetch_open_orders, symbol, max_retries=2, base_delay=3.0)
        for order in open_orders or []:
            oid = order.get("id")
            if not oid:
                continue
            try:
                try:
                    call_with_429_retry(exchange.cancel_order, oid, symbol, params=params, max_retries=2, base_delay=3.0)
                except TypeError:
                    call_with_429_retry(exchange.cancel_order, oid, symbol, max_retries=2, base_delay=3.0)
            except Exception as e:
                all_cancelled = False
                print(f"Erreur d'annulation de l'ordre {oid} sur {symbol}: {e}", flush=True)
    except Exception as cancel_err:
        all_cancelled = False
        print(f"Note: Impossible de récupérer les ordres ouverts sur {symbol}: {cancel_err}", flush=True)
    return all_cancelled


def _order_trigger_price(order: dict) -> float:
    info = order.get("info") or {}
    for key in ("triggerPrice", "stopPrice", "stopLossPrice", "takeProfitPrice", "price"):
        val = order.get("triggerPrice") if key == "triggerPrice" else None
        if val is None:
            val = order.get(key) if key in ("stopPrice", "price") else None
        if val is None:
            val = info.get(key)
        try:
            px = float(val or 0.0)
        except Exception:
            px = 0.0
        if px > 0:
            return px
    return 0.0


def _fetch_open_orders_safe(symbol) -> list:
    dex_key = _dex_key_for_symbol(symbol)
    params = {"dex": dex_key} if dex_key else {}
    try:
        orders = call_with_429_retry(exchange.fetch_open_orders, symbol, params=params, max_retries=2, base_delay=3.0)
    except TypeError:
        orders = call_with_429_retry(exchange.fetch_open_orders, symbol, max_retries=2, base_delay=3.0)
    return orders or []


def verify_protection_order(symbol, order_id, expected_price: float) -> bool:
    """Confirme qu'un ordre de protection précis est ouvert sur l'exchange.

    Correspondance stricte par id : l'ancien repli « trigger proche »
    pouvait valider l'ordre d'entrée opposé OCO (trigger à 0,05 % du
    stop) à la place du SL. Un stop-LIMIT (isMarket=false, prix limite
    au trigger) est refusé : traversé en mouvement rapide, il ne clôture
    pas (incident 24/12/2026). Seul un trigger market est accepté quand
    l'exchange expose le type d'ordre.
    """
    if not order_id:
        return False
    for _attempt in range(max(1, PROTECTION_VERIFY_RETRIES)):
        try:
            orders = _fetch_open_orders_safe(symbol)
        except Exception:
            orders = []
        for order in orders:
            if str(order.get("id") or "") != str(order_id):
                continue
            info = order.get("info") or {}
            order_type = str(info.get("orderType") or order.get("type") or "")
            if "stop" in order_type.lower() and "limit" in order_type.lower():
                print(f"⚠️ SL {order_id} sur {symbol} est un stop-limit ({order_type}), refusé", flush=True)
                return False
            trig = _order_trigger_price(order)
            if expected_price > 0 and trig > 0 and abs(trig - expected_price) / expected_price > 0.001:
                return False
            return True
        time.sleep(1.0)
    return False


def place_protection_orders_checked(symbol, side, amount, sl_price, tp_price, spot_mode) -> dict:
    """Place SL/TP exchange et vérifie leur présence réelle.

    Retourne {"sl_ok": bool, "tp_ok": bool, "tags": [...], "sl_order_id": ...}.
    En DRY_RUN/spot/sans SL exchange, sl_ok vaut True (rien à confirmer).
    """
    result = {"sl_ok": True, "tp_ok": True, "tags": ["Suivi-Boucle"], "sl_order_id": None, "tp_order_id": None}
    if DRY_RUN or spot_mode or not PLACE_EXCHANGE_SL_TP:
        return result

    placed = []
    close_side = "sell" if side == "long" else "buy"
    dex_key = _dex_key_for_symbol(symbol)
    base_params = {"reduceOnly": True}
    if dex_key:
        base_params["dex"] = dex_key

    # SL en trigger MARKET uniquement : chez ccxt/Hyperliquid, seul
    # type="market" donne isMarket=true ; "stopLoss"/"stop" posent un
    # stop-limit au prix du trigger, traversable sans exécution
    # (incident OCO 24/12/2026). Le slippage borne le prix limite (p)
    # à ±5 % du trigger : l'exécution prime sur le slippage.
    sl_attempts = [
        ("market", close_side, amount, sl_price,
         {**base_params, "stopLossPrice": sl_price, "triggerPrice": sl_price,
          "slippage": SL_TRIGGER_SLIPPAGE}),
    ]
    sl_ok = False
    sl_order_id = None
    for round_idx in range(2):
        for otype, oside, oamt, opx, oparams in sl_attempts:
            try:
                resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
                if resp and (resp.get("id") or resp.get("info")):
                    sl_order_id = resp.get("id")
                    if verify_protection_order(symbol, sl_order_id, float(sl_price or 0.0)):
                        sl_ok = True
                        break
                    print(f"⚠️ SL placé mais non retrouvé dans les ordres ouverts sur {symbol} (round {round_idx + 1})", flush=True)
            except Exception:
                continue
        if sl_ok:
            break
        time.sleep(2.0)

    if sl_ok:
        placed.append(f"SL@{sl_price}")
    else:
        warn_sl = f"⚠️ SL exchange NON confirmé sur {symbol} après vérification"
        print(warn_sl, flush=True)
        log_event(warn_sl, is_trade=False)

    tp_attempts = [
        ("limit", close_side, amount, tp_price, {**base_params, "postOnly": True}),
        ("takeProfit", close_side, amount, None, {**base_params, "takeProfitPrice": tp_price, "triggerPrice": tp_price}),
        ("takeProfit", close_side, amount, tp_price, {**base_params, "triggerPrice": tp_price}),
    ]
    tp_ok = False
    tp_order_id = None
    for otype, oside, oamt, opx, oparams in tp_attempts:
        try:
            resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
            if resp and (resp.get("id") or resp.get("info")):
                tp_order_id = resp.get("id")
                if verify_protection_order(symbol, tp_order_id, float(tp_price or 0.0)):
                    tp_ok = True
                    placed.append(f"TP@{tp_price}")
                    break
                print(f"⚠️ TP placé mais non retrouvé dans les ordres ouverts sur {symbol}", flush=True)
        except Exception:
            continue

    result.update({
        "sl_ok": sl_ok,
        "tp_ok": tp_ok,
        "tags": placed if placed else ["Suivi-Boucle"],
        "sl_order_id": sl_order_id,
        "tp_order_id": tp_order_id,
    })
    return result


def place_protection_orders(symbol, side, amount, sl_price, tp_price, spot_mode):
    return place_protection_orders_checked(symbol, side, amount, sl_price, tp_price, spot_mode)["tags"]


def ensure_position_protected(symbol, pos) -> bool:
    """Re-place les protections d'une position encore ouverte (après échec de fermeture)."""
    if DRY_RUN or is_spot_symbol(symbol) or not PLACE_EXCHANGE_SL_TP:
        return True
    side = str(pos.get("side") or "")
    contracts = float(pos.get("contracts") or 0.0)
    entry = float(pos.get("entry_price") or 0.0)
    if side not in ("long", "short") or contracts <= 0 or entry <= 0:
        return False
    with state_lock:
        meta = dict(active_position_meta.get(symbol) or {})
    sl_price = float(meta.get("last_synced_sl") or meta.get("initial_sl_price") or 0.0)
    if sl_price <= 0:
        loss_cap = float(meta.get("copy_risk_usdc") or 0.0) or float(MAX_LOSS_PER_TRADE_USDC)
        sl_price = compute_usdc_sl_price(side, entry, contracts, loss_cap)
    tp_price = float(meta.get("tp_price") or 0.0)
    if tp_price <= 0:
        tp_price = entry * 1.024 if side == "long" else entry * 0.976
    sl_price = _safe_price_precision(symbol, sl_price)
    tp_price = _safe_price_precision(symbol, tp_price)
    checked = place_protection_orders_checked(symbol, side, contracts, sl_price, tp_price, False)
    if checked["sl_ok"]:
        with state_lock:
            if symbol in active_position_meta:
                active_position_meta[symbol]["last_synced_sl"] = sl_price
        save_daily_state()
        print(f"🛡️ Protections replacées sur {symbol} : SL {sl_price}$ / TP {tp_price}$", flush=True)
        return True
    alert = f"🚨 Position {symbol} toujours ouverte SANS SL exchange confirmé : intervention manuelle requise"
    print(alert, flush=True)
    log_event(alert, is_trade=True)
    send_telegram_message(alert)
    return False


def sync_trailing_sl_on_exchange(symbol, side, amount, new_sl_price, tp_price, spot_mode) -> bool:
    """Déplace le SL trailing sans trou de protection.

    Le nouveau SL est placé et vérifié AVANT d'annuler les anciens ordres.
    Si le nouveau SL échoue, les anciennes protections restent en place.
    """
    if DRY_RUN or spot_mode or not PLACE_EXCHANGE_SL_TP:
        return False
    sl_prec = _safe_price_precision(symbol, new_sl_price)
    tp_prec = _safe_price_precision(symbol, tp_price)
    try:
        old_ids = {str(o.get("id")) for o in _fetch_open_orders_safe(symbol) if o.get("id")}
    except Exception:
        old_ids = set()

    checked = place_protection_orders_checked(symbol, side, amount, sl_prec, tp_prec, spot_mode)
    if not checked["sl_ok"]:
        print(f"⚠️ Sync trailing SL sur {symbol} abandonnée : nouveau SL non confirmé, anciennes protections conservées", flush=True)
        return False

    new_ids = {str(x) for x in (checked.get("sl_order_id"), checked.get("tp_order_id")) if x}
    dex_key = _dex_key_for_symbol(symbol)
    params = {"dex": dex_key} if dex_key else {}
    for oid in old_ids - new_ids:
        try:
            try:
                call_with_429_retry(exchange.cancel_order, oid, symbol, params=params, max_retries=2, base_delay=3.0)
            except TypeError:
                call_with_429_retry(exchange.cancel_order, oid, symbol, max_retries=2, base_delay=3.0)
        except Exception as e:
            print(f"⚠️ Ancien ordre {oid} non annulé sur {symbol} : {e}", flush=True)
    return True


def place_limit_maker_entry(symbol, side, amount, price, dex_key, timeout_sec=None):
    if DRY_RUN:
        return True, price, amount, None

    timeout_sec = timeout_sec if timeout_sec is not None else MAKER_ENTRY_TIMEOUT_SEC
    offset = MAKER_ENTRY_OFFSET_PCT

    if side == "long":
        raw_px = price * (1.0 - offset)
    else:
        raw_px = price * (1.0 + offset)

    limit_px = _safe_price_precision(symbol, raw_px)

    order_side = "buy" if side == "long" else "sell"
    params = {"postOnly": True}
    if dex_key:
        params["dex"] = dex_key

    order_id = None
    try:
        resp = call_with_429_retry(
            exchange.create_order, symbol, "limit", order_side, amount, limit_px, params=params
        )
        if not resp or (not resp.get("id") and not resp.get("info")):
            return False, price, 0.0, None
        order_id = resp.get("id")
    except Exception:
        return False, price, 0.0, None

    if not order_id:
        return False, price, 0.0, None

    start = time.time()
    filled_amt = 0.0
    avg_px = limit_px

    while time.time() - start < timeout_sec:
        time.sleep(1.0)
        try:
            fetch_params = {"dex": dex_key} if dex_key else {}
            o = call_with_429_retry(exchange.fetch_order, order_id, symbol, params=fetch_params, max_retries=1, base_delay=1.5)
            status = str(o.get("status") or "").lower()
            f_amt = float(o.get("filled") or 0.0)
            f_avg = float(o.get("average") or o.get("price") or 0.0)
            if f_amt > 0:
                filled_amt = f_amt
                if f_avg > 0:
                    avg_px = f_avg
            if status == "closed" and filled_amt > 0:
                return True, avg_px, filled_amt, order_id
            if status in ("canceled", "expired", "rejected"):
                return (filled_amt > 0), avg_px, filled_amt, order_id
        except Exception:
            continue

    try:
        cancel_params = {"dex": dex_key} if dex_key else {}
        call_with_429_retry(exchange.cancel_order, order_id, symbol, params=cancel_params, max_retries=1, base_delay=1.5)
    except Exception:
        pass

    if filled_amt > 0:
        return True, avg_px, filled_amt, order_id
    return False, price, 0.0, order_id


def interpret_fill(filled_raw: float, position_contracts: float) -> tuple[float, bool]:
    """Détermine la quantité réellement remplie, sans jamais la supposer.

    Priorité à la quantité de l'ordre ; sinon à la position constatée sur
    l'exchange. Sans preuve, le fill n'est pas confirmé.
    """
    try:
        filled = float(filled_raw or 0.0)
    except Exception:
        filled = 0.0
    if filled > 0:
        return filled, True
    try:
        pos_amt = float(position_contracts or 0.0)
    except Exception:
        pos_amt = 0.0
    if pos_amt > 0:
        return pos_amt, True
    return 0.0, False


def execute_entry_order(symbol, side, amount, live_price, dex_key, spot_mode):
    if DRY_RUN:
        return True, live_price, amount, None, ""

    if USE_MAKER_ENTRY and not spot_mode:
        ok, avg, filled, oid = place_limit_maker_entry(symbol, side, amount, live_price, dex_key)
        if ok and filled > 0:
            return True, avg, filled, oid, ""
        if not MAKER_FALLBACK_MARKET:
            return False, live_price, 0.0, oid, "Entrée maker non remplie"

    order_side = "buy" if side == "long" else "sell"
    params = {"slippage": MARKET_SLIPPAGE}
    if dex_key:
        params["dex"] = dex_key
    resp = call_with_429_retry(exchange.create_order, symbol, "market", order_side, amount, live_price, params=params)
    if not resp or (not resp.get("id") and not resp.get("info")):
        return False, live_price, 0.0, None, "Ordre market non confirmé"
    order_id = resp.get("id")
    avg = float(resp.get("average") or resp.get("price") or 0.0)
    filled_raw = float(resp.get("filled") or 0.0)

    # Vérification du fill : ordre relu, puis position constatée. Jamais supposé.
    if filled_raw <= 0 and order_id:
        for _attempt in range(3):
            time.sleep(1.0)
            try:
                fetch_params = {"dex": dex_key} if dex_key else {}
                fetched = call_with_429_retry(exchange.fetch_order, order_id, symbol, params=fetch_params, max_retries=1, base_delay=1.5)
                filled_raw = float(fetched.get("filled") or 0.0)
                fetched_avg = float(fetched.get("average") or fetched.get("price") or 0.0)
                if fetched_avg > 0:
                    avg = fetched_avg
                if filled_raw > 0:
                    break
            except Exception:
                continue

    position_contracts = 0.0
    position_entry = 0.0
    if filled_raw <= 0:
        live_pos = get_open_position(symbol, current_price=live_price, snapshot=None)
        if live_pos:
            position_contracts = float(live_pos.get("contracts") or 0.0)
            position_entry = float(live_pos.get("entry_price") or 0.0)

    filled, confirmed = interpret_fill(filled_raw, position_contracts)
    if not confirmed:
        return False, live_price, 0.0, order_id, "Fill non confirmé (ni ordre ni position constatés)"
    if avg <= 0:
        avg = position_entry if position_entry > 0 else live_price
    if filled < amount:
        print(f"ℹ️ Fill partiel sur {symbol} : {filled} / {amount} demandé", flush=True)
    return True, avg, filled, order_id, ""


def close_position(symbol, pos, reason, price, pnl_pct, real_pnl_usdc, closed_bar_ts=None, balance_hint=None):
    global daily_losses, consecutive_losses, daily_realized_pnl_usdc, dry_realized_total_usdc

    side = pos["side"]
    contracts = float(pos["contracts"])
    spot_mode = is_spot_symbol(symbol)
    cfg = PAIR_CONFIGS.get(symbol) or next(iter(PAIR_CONFIGS.values()))
    # Méta capturée avant tout pop : un trade pro fermé par le bot doit
    # être journalisé avec son risque/peak (défaut du 2026-12-17).
    with state_lock:
        close_meta = dict(active_position_meta.get(symbol) or {})
    is_pro_close = str(close_meta.get("source") or "") in ("pro", "us_open_oco")

    try:
        if DRY_RUN:
            with state_lock:
                dry_run_positions.pop(symbol, None)
        else:
            live_pos = get_open_position(symbol, current_price=price, snapshot=None)
            if not live_pos or float(live_pos.get("contracts") or 0.0) <= 0:
                cancel_open_orders_for_symbol(symbol)
                with state_lock:
                    if is_pro_close:
                        _journal_pending_meta[symbol] = dict(close_meta)
                    active_position_meta.pop(symbol, None)
                    copy_opened_symbols.discard(symbol)
                    last_closed_side[symbol] = side
                    last_trade_bar_ts[symbol] = closed_bar_ts
                    last_close_epoch_sec[symbol] = time.time()
                sync_external_closures([symbol])
                save_daily_state()
                return f"ℹ️ Position {symbol} déjà clôturée sur Hyperliquid"

            contracts = float(live_pos["contracts"])
            cancel_open_orders_for_symbol(symbol)
            dex_key = _dex_key_for_symbol(symbol)
            try:
                if side == "long":
                    params = {"slippage": MARKET_SLIPPAGE} if spot_mode else {"slippage": MARKET_SLIPPAGE, "reduceOnly": True}
                    if dex_key:
                        params["dex"] = dex_key
                    call_with_429_retry(exchange.create_order, symbol, "market", "sell", contracts, price, params=params)
                else:
                    params = {"slippage": MARKET_SLIPPAGE, "reduceOnly": True}
                    if dex_key:
                        params["dex"] = dex_key
                    call_with_429_retry(exchange.create_order, symbol, "market", "buy", contracts, price, params=params)
            except Exception as order_err:
                if "reduce only order would increase position" in str(order_err).lower():
                    with state_lock:
                        if is_pro_close:
                            _journal_pending_meta[symbol] = dict(close_meta)
                        active_position_meta.pop(symbol, None)
                        copy_opened_symbols.discard(symbol)
                        last_closed_side[symbol] = side
                        last_trade_bar_ts[symbol] = closed_bar_ts
                        last_close_epoch_sec[symbol] = time.time()
                    sync_external_closures([symbol])
                    save_daily_state()
                    return f"ℹ️ Position {symbol} déjà fermée sur Hyperliquid"
                raise

            # Vérification de la fermeture : la position doit avoir disparu.
            still_open = get_open_position(symbol, current_price=price, snapshot=None)
            if still_open and float(still_open.get("contracts") or 0.0) > 0:
                fail_msg = (
                    f"🚨 Fermeture NON confirmée sur {symbol} : position toujours ouverte "
                    f"({float(still_open.get('contracts') or 0.0)} contrats). Protections replacées, nouvelle tentative au prochain cycle."
                )
                print(fail_msg, flush=True)
                log_event(fail_msg, is_trade=True)
                send_telegram_message(fail_msg)
                ensure_position_protected(symbol, still_open)
                return fail_msg

        net_real_pnl = real_pnl_usdc
        used_fee = 0.0
        fee_source = "estimation"

        close_fill_id = ""
        close_fill_price = 0.0
        close_fill_ts = 0
        if not DRY_RUN:
            fetched_net, fetched_fee, close_fill_id, close_fill_price, close_fill_ts = fetch_real_close_fill(symbol, fallback_pnl=real_pnl_usdc)
            if fetched_fee > 0.0 or fetched_net != real_pnl_usdc:
                net_real_pnl = fetched_net
                used_fee = fetched_fee
                fee_source = "réel"

        if fee_source == "estimation":
            used_fee = estimate_roundtrip_fees_usdc(pos, cfg)
            net_real_pnl = real_pnl_usdc - used_fee

        # Trade pro fermé par le bot (TP/TRAIL/BE...) : journaliser et
        # comptabiliser ici, exactement comme sync_external_closures le
        # fait pour une clôture exchange, et marquer le fill comme vu.
        # Sans cela, la sync ré-agrégeait ce fill au trade suivant et le
        # PnL jour le comptait deux fois (défaut du 2026-12-17).
        pro_recorded = False
        if not DRY_RUN and is_pro_close:
            entry_fees = 0.0
            funding_net = 0.0
            if fee_source == "réel":
                _entry_ms = _ts_to_ms(close_meta.get("entry_bar_ts"))
                if _entry_ms:
                    entry_fees = _entry_fees_since(symbol, _entry_ms - 120000, _entry_ms + 600000)
                    funding_net = _funding_net_since(symbol, _entry_ms)
                net_real_pnl = net_pnl_with_costs(net_real_pnl, entry_fees, funding_net)
            # En estimation, net_real_pnl déduit déjà les frais aller-retour
            # estimés : ne pas soustraire en plus les frais d'entrée.
            if close_fill_id:
                with state_lock:
                    seen_trade_ids.add(close_fill_id)
            _record_closed_trade(
                symbol, net_real_pnl, entry_fees, funding_net, close_meta,
                exit_price=close_fill_price or None,
                fill_ts_ms=close_fill_ts or None,
            )
            pro_recorded = True

        direction_label = "LONG" if side == "long" else "SHORT"
        with state_lock:
            active_position_meta.pop(symbol, None)
            copy_opened_symbols.discard(symbol)
            last_closed_side[symbol] = side
            last_trade_bar_ts[symbol] = closed_bar_ts
            last_close_epoch_sec[symbol] = time.time()
            if not pro_recorded:
                daily_realized_pnl_usdc += net_real_pnl
                if DRY_RUN:
                    dry_realized_total_usdc += net_real_pnl
                if net_real_pnl < 0:
                    daily_losses += 1
                    consecutive_losses += 1
                else:
                    consecutive_losses = 0
            losses_now = daily_losses
            pnl_day_now = daily_realized_pnl_usdc

        prefix = "🧪 [DRY_RUN] " if DRY_RUN else ""
        msg = (
            f"{prefix}🔒 CLÔTURE {direction_label} ({reason}) sur {symbol}\n"
            f"Taille: {contracts} | Prix: {price}$ | "
            f"PnL brut: {real_pnl_usdc:+.4f} USDC | Frais ({fee_source}): -{used_fee:.4f} USDC | "
            f"PnL NET: {net_real_pnl:+.4f} USDC ({pnl_pct * 100:+.2f}%)\n"
            f"PnL jour net: {pnl_day_now:+.2f} USDC | Pertes jour: {losses_now}"
        )
        print(msg, flush=True)
        log_event(
            f"{prefix}FERMETURE {direction_label} ({reason}) {symbol} @ {price}$ | "
            f"Brut {real_pnl_usdc:+.4f} → NET {net_real_pnl:+.4f} USDC",
            is_trade=True,
        )
        send_telegram_message(msg)

        try:
            balance_to_send = float(balance_hint) if balance_hint is not None else last_free_usdc
            action_cerveau = "STOP" if ("SL" in reason or "Stop" in reason) else "SELL"
            envoyer_au_cerveau(action_cerveau, symbol, f"{reason} (Net {net_real_pnl:+.4f}$)", balance_to_send)
        except Exception as e:
            print(f"⚠️ Erreur d'envoi au cerveau (clôture) : {e}", flush=True)

        exit_bar = closed_bar_ts if closed_bar_ts is not None else int(pd.Timestamp.now("UTC").timestamp() * 1000)
        append_trade_to_csv(
            symbol=symbol,
            side=side,
            entry_price=float(pos.get("entry_price") or 0.0),
            exit_price=float(price),
            contracts=contracts,
            notional=float(pos.get("notional") or (contracts * price)),
            gross_pnl=real_pnl_usdc,
            fee_paid=used_fee,
            net_pnl=net_real_pnl,
            fee_source=fee_source,
            reason=reason,
            exit_bar_ts=exit_bar,
        )
        save_daily_state()
        return f"🔒 Position {direction_label} clôturée ({reason}) sur {symbol}"

    except Exception as e:
        error_msg = f"🚨 ÉCHEC CRITIQUE DE CLÔTURE sur {symbol} ({side}) : {e}"
        print(error_msg, flush=True)
        log_event(error_msg, is_trade=True)
        send_telegram_message(error_msg)
        # Les protections ont pu être annulées avant l'échec : on les replace.
        if not DRY_RUN:
            try:
                remaining = get_open_position(symbol, current_price=price, snapshot=None)
                if remaining and float(remaining.get("contracts") or 0.0) > 0:
                    ensure_position_protected(symbol, remaining)
            except Exception as protect_err:
                print(f"⚠️ Re-protection impossible sur {symbol} : {protect_err}", flush=True)
        return error_msg


def is_daily_stop_hit():
    with state_lock:
        trades_now = daily_trades
        losses_now = daily_losses
        consec_now = consecutive_losses
        pnl_now = daily_realized_pnl_usdc
        eq_ref = daily_start_equity

    if MAX_DAILY_TRADES > 0 and trades_now >= MAX_DAILY_TRADES:
        return True, f"Limite journalière de trades atteinte ({trades_now}/{MAX_DAILY_TRADES})"
    if MAX_DAILY_LOSSES > 0 and losses_now >= MAX_DAILY_LOSSES:
        return True, f"Limite journalière de pertes atteinte ({losses_now}/{MAX_DAILY_LOSSES})"
    if MAX_CONSECUTIVE_LOSSES > 0 and consec_now >= MAX_CONSECUTIVE_LOSSES:
        return True, f"Série de pertes consécutives atteinte ({consec_now}/{MAX_CONSECUTIVE_LOSSES})"
    if MAX_DAILY_LOSS_PCT > 0.0 and eq_ref and eq_ref > 0:
        loss_pct = (-pnl_now / eq_ref) * 100.0
        if loss_pct >= MAX_DAILY_LOSS_PCT:
            return True, f"Stop journalier en % atteint ({loss_pct:.2f}% >= {MAX_DAILY_LOSS_PCT:.2f}%)"
    return False, ""


def calculate_position_notional_and_size(symbol: str, live_price: float, free_usdc: float, cfg: ScalpingPairConfig, spot_mode: bool):
    eff_lev = 1 if spot_mode else get_max_leverage_for_symbol(symbol, cfg)
    margin_ratio = max(0.10, min(MAX_MARGIN_USAGE_PCT / 100.0, 0.95))
    max_affordable_notional = free_usdc * eff_lev * margin_ratio
    notional_cap = MAX_OPEN_NOTIONAL_USDC if MAX_OPEN_NOTIONAL_USDC > 0 else max_affordable_notional
    min_notional_allowed = 10.0

    if max_affordable_notional < min_notional_allowed:
        return 0.0, 0.0, f"Marge insuffisante ({max_affordable_notional:.2f} < {min_notional_allowed:.2f} USDC)"

    if USE_FULL_CAPITAL:
        desired_notional = max_affordable_notional
    else:
        desired_notional = min(cfg.target_notional, max_affordable_notional)

    final_notional = min(desired_notional, notional_cap, max_affordable_notional)

    raw_amount = final_notional / live_price
    amount = _safe_amount_precision(symbol, raw_amount)

    if amount <= 0:
        return 0.0, 0.0, f"Quantité arrondie à 0 sur {symbol}"

    actual_notional = amount * live_price
    if actual_notional < min_notional_allowed:
        return 0.0, 0.0, f"Notionnel trop faible ({actual_notional:.2f} < {min_notional_allowed:.2f} USDC)"

    required_margin = 0.0 if spot_mode else (actual_notional / eff_lev)
    if free_usdc < required_margin:
        return 0.0, 0.0, f"Solde insuffisant ({free_usdc:.2f} < {required_margin:.2f} USDC)"

    return amount, required_margin, ""


def open_position_with_side(
    symbol: str,
    chosen_side: str,
    amount: float,
    required_margin: float,
    live_price: float,
    eff_leverage: int,
    spot_mode: bool,
    sl_dist_ratio: float,
    tp_dist_ratio: float,
    current_bar_ts: int,
    free_usdc: float,
    used_margin_usdc: float,
    total_open_positions: int,
    is_copy_trade: bool = False,
    is_pro_trade: bool = False,
    max_loss_usdc: float | None = None,
    copy_coin: str = "",
    copy_trader_address: str = "",
):
    global daily_trades
    if total_open_positions >= 1:
        return False, "⏸️ 1 seul trade à la fois : position déjà ouverte", free_usdc, total_open_positions, used_margin_usdc
    # Garde meta (fail-closed) : la mémoire interne connaît une position,
    # même si le snapshot exchange du scan est revenu vide. Ne jamais
    # ouvrir par-dessus (renforcement BTC du 2026-12-23 14:02).
    # Exclusion mutuelle OCO ouverture US : tant que les ordres cassure
    # sont en attente (ou la position OCO ouverte), aucun autre moteur
    # (pro v2.1, copy, legacy) ne peut ouvrir — jamais de cumul.
    with state_lock:
        oco_status = str(us_open_oco_state.get("status") or "")
    if oco_status in ("pending", "open", "triggered_unknown"):
        return (
            False,
            f"⏸️ Entrée refusée sur {symbol} : OCO ouverture US {oco_status} (exclusion mutuelle)",
            free_usdc, total_open_positions, used_margin_usdc,
        )
    with state_lock:
        meta_symbols = list(active_position_meta.keys())
    if meta_symbols:
        return (
            False,
            f"⏸️ Entrée refusée : position connue en mémoire ({', '.join(meta_symbols)}), snapshot ignoré",
            free_usdc, total_open_positions, used_margin_usdc,
        )
    # Re-contrôle frais juste avant l'ordre : position présente sur
    # l'exchange ou lecture impossible = refus.
    if not DRY_RUN and not spot_mode:
        existing_pos, read_ok = fetch_open_position_checked(symbol)
        if not read_ok:
            return False, f"⏸️ Entrée refusée sur {symbol} : re-contrôle position impossible (fail-closed)", free_usdc, total_open_positions, used_margin_usdc
        if existing_pos:
            return False, f"⏸️ Entrée refusée sur {symbol} : position déjà ouverte sur l'exchange", free_usdc, total_open_positions, used_margin_usdc

    cfg_check = PAIR_CONFIGS.get(symbol)
    # Les copies suivent le planning de copie (is_coin_allowed_for_copy,
    # vérifié par l'appelant). Le scalping pro suit sa propre garde
    # (pro_schedule_block) : le planning historique or-semaine/BTC-week-end
    # venait de la rotation copy et bloquait toutes les entrées pro BTC
    # en semaine (constaté le 2026-12-17 : 13 signaux BTC en 48 h perdus).
    if cfg_check and not is_copy_trade:
        if is_pro_trade:
            reason_block = pro_schedule_block(
                cfg_check.asset_class,
                is_weekend_utc(pd.Timestamp.now("UTC")),
                weekend_gold_allowed=WEEKEND_TRADES_GOLD,
            )
            if reason_block:
                return False, f"🔒 Ouverture bloquée sur {symbol} : {reason_block}", free_usdc, total_open_positions, used_margin_usdc
        else:
            allowed_now, reason_block = is_pair_allowed_for_schedule(cfg_check, pd.Timestamp.now("UTC"))
            if not allowed_now:
                return False, f"🔒 Ouverture bloquée sur {symbol} : {reason_block}", free_usdc, total_open_positions, used_margin_usdc

    # Perte max du trade : valeur explicite (copy proportionnel au risque)
    # ou plafond fixe historique pour le scalping autonome.
    loss_cap_usdc = float(max_loss_usdc) if max_loss_usdc is not None else float(MAX_LOSS_PER_TRADE_USDC)

    dex_key = _dex_key_for_symbol(symbol)
    if chosen_side == "long":
        sl_raw = compute_usdc_sl_price("long", live_price, amount, loss_cap_usdc) if loss_cap_usdc > 0 else live_price * (1.0 - sl_dist_ratio)
        tp_raw = live_price * (1.0 + tp_dist_ratio)
    else:
        sl_raw = compute_usdc_sl_price("short", live_price, amount, loss_cap_usdc) if loss_cap_usdc > 0 else live_price * (1.0 + sl_dist_ratio)
        tp_raw = live_price * (1.0 - tp_dist_ratio)

    sl_val = _safe_price_precision(symbol, sl_raw)
    tp_val = _safe_price_precision(symbol, tp_raw)
    dir_up = "LONG" if chosen_side == "long" else "SHORT"
    brain_act = "BUY" if chosen_side == "long" else "SELL"
    tag_copy = "[COPY] " if is_copy_trade else ""

    if DRY_RUN:
        with state_lock:
            dry_run_positions[symbol] = {
                "side": chosen_side,
                "contracts": amount,
                "entry_price": live_price,
                "margin_used": required_margin,
            }
            active_position_meta[symbol] = {
                "side": chosen_side,
                "entry_price": live_price,
                "entry_bar_ts": current_bar_ts,
                "peak_price": live_price,
                "trough_price": live_price,
                "peak_pnl_usdc": 0.0,
                "peak_net_pnl_usdc": 0.0,
                "trailing_active": False,
                "initial_sl_price": sl_val,
                "last_synced_sl": sl_val,
                "tp_price": tp_val,
                "source": "copy" if is_copy_trade else "scalping",
                "copy_coin": copy_coin,
                "copy_trader_address": copy_trader_address,
                "copy_risk_usdc": loss_cap_usdc if is_copy_trade else 0.0,
                "copy_exit_confirmations": 0,
            }
            if is_copy_trade:
                copy_opened_symbols.add(symbol)
            daily_trades += 1
        free_usdc = max(0.0, free_usdc - required_margin)
        used_margin_usdc += required_margin
        total_open_positions = 1
        msg = f"🧪 [DRY_RUN] {tag_copy}ENTRÉE {dir_up} sur {symbol} @ {live_price}$ | Taille: {amount} (~{amount * live_price:.2f}$ @ {eff_leverage}x) | SL {sl_val}$ / TP {tp_val}$"
        save_daily_state()
        avg_px = live_price
        active_amt = amount
    else:
        ok, avg_px, active_amt, _, err = execute_entry_order(
            symbol, chosen_side, amount, live_price, dex_key, spot_mode
        )
        if not ok:
            return False, f"⏸️ {tag_copy}Entrée {dir_up} abandonnée sur {symbol} ({err})", free_usdc, total_open_positions, used_margin_usdc

        if chosen_side == "long":
            sl_calc = compute_usdc_sl_price("long", avg_px, active_amt, loss_cap_usdc) if loss_cap_usdc > 0 else avg_px * (1.0 - sl_dist_ratio)
            tp_calc = avg_px * (1.0 + tp_dist_ratio)
        else:
            sl_calc = compute_usdc_sl_price("short", avg_px, active_amt, loss_cap_usdc) if loss_cap_usdc > 0 else avg_px * (1.0 + sl_dist_ratio)
            tp_calc = avg_px * (1.0 - tp_dist_ratio)

        sl_val = _safe_price_precision(symbol, sl_calc)
        tp_val = _safe_price_precision(symbol, tp_calc)
        checked = place_protection_orders_checked(symbol, chosen_side, active_amt, sl_val, tp_val, spot_mode)
        prot_tags = checked["tags"]
        prot_txt = f" | Protections: {', '.join(prot_tags)}" if prot_tags else ""

        if REQUIRE_EXCHANGE_SL and PLACE_EXCHANGE_SL_TP and not spot_mode and not checked["sl_ok"]:
            # Fail-safe : pas de position sans SL exchange confirmé.
            alert = f"🚨 {tag_copy}SL exchange non confirmé sur {symbol} : fermeture immédiate de la position"
            print(alert, flush=True)
            log_event(alert, is_trade=True)
            send_telegram_message(alert)
            with state_lock:
                daily_trades += 1
            emergency_pos = {
                "side": chosen_side,
                "contracts": active_amt,
                "entry_price": avg_px,
                "notional": active_amt * avg_px,
            }
            close_position(
                symbol,
                emergency_pos,
                "SL exchange non confirmé (fermeture de sécurité)",
                live_price,
                0.0,
                0.0,
                current_bar_ts,
                balance_hint=free_usdc,
            )
            return False, alert, free_usdc, total_open_positions, used_margin_usdc

        with state_lock:
            active_position_meta[symbol] = {
                "side": chosen_side,
                "entry_price": avg_px,
                "entry_bar_ts": current_bar_ts,
                "peak_price": max(avg_px, live_price),
                "trough_price": min(avg_px, live_price),
                "peak_pnl_usdc": 0.0,
                "peak_net_pnl_usdc": 0.0,
                "trailing_active": False,
                "initial_sl_price": sl_val,
                "last_synced_sl": sl_val,
                "tp_price": tp_val,
                "source": "copy" if is_copy_trade else "scalping",
                "copy_coin": copy_coin,
                "copy_trader_address": copy_trader_address,
                "copy_risk_usdc": loss_cap_usdc if is_copy_trade else 0.0,
                "copy_exit_confirmations": 0,
            }
            if is_copy_trade:
                copy_opened_symbols.add(symbol)
            daily_trades += 1
        total_open_positions = 1
        free_usdc = max(0.0, free_usdc - required_margin)
        used_margin_usdc += required_margin
        save_daily_state()

        msg = (
            f"⚡ {tag_copy}ORDRE {dir_up} EXÉCUTÉ sur {symbol} @ {avg_px}$\n"
            f"Taille: {active_amt} (~{active_amt * avg_px:.2f} USDC @ {eff_leverage}x)\n"
            f"SL: {sl_val}$ | TP: {tp_val}${prot_txt}"
        )

    log_event(f"{tag_copy}OUVERTURE {dir_up} {symbol} @ {avg_px}$ | Taille {active_amt} ({eff_leverage}x) | SL {sl_val}$ / TP {tp_val}$", is_trade=True)
    send_telegram_message(msg)
    try:
        free_now, total_now = get_free_and_total_usdc()
        envoyer_au_cerveau(brain_act, symbol, f"{tag_copy}Ouverture {dir_up} @ {avg_px}$ ({eff_leverage}x)", total_now if total_now else free_now)
    except Exception as e:
        print(f"⚠️ Erreur d'envoi au cerveau ({dir_up}) : {e}", flush=True)

    return True, msg, free_usdc, total_open_positions, used_margin_usdc


def _pro_tf_snapshot(symbol: str, timeframe: str, limit: int) -> dict:
    """Instantané d'indicateurs sur la dernière bougie clôturée du timeframe."""
    dex_key = _dex_key_for_symbol(symbol)
    ohlcv = _fetch_ohlcv_safe(symbol, timeframe=timeframe, limit=limit, dex_key=dex_key)
    if not ohlcv or len(ohlcv) < 30:
        return {}
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    close = df["close"].astype(float)
    ema21 = close.ewm(span=21, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()
    rsi7 = wilders_rsi(close, period=7)
    atr = calculate_atr(df)
    adx = calculate_adx(df, atr)
    vol_mean = df["volume"].astype(float).rolling(20).mean()
    i = -2  # dernière bougie clôturée
    c = float(close.iloc[i])
    a = float(atr.iloc[i])
    vm = float(vol_mean.iloc[i]) if pd.notna(vol_mean.iloc[i]) else 0.0
    # Canal Donchian des 20 bougies clôturées précédentes (hors bougie i).
    don_high = float(df["high"].astype(float).iloc[i - 20 : i].max())
    don_low = float(df["low"].astype(float).iloc[i - 20 : i].min())
    return {
        "bar_ts": int(df["timestamp"].iloc[i]),
        "open": float(df["open"].iloc[i]),
        "high": float(df["high"].iloc[i]),
        "low": float(df["low"].iloc[i]),
        "close": c,
        "ema21": float(ema21.iloc[i]),
        "ema50": float(ema50.iloc[i]),
        "ema200": float(ema200.iloc[i]),
        "rsi7": float(rsi7.iloc[i]) if pd.notna(rsi7.iloc[i]) else 50.0,
        "rsi7_prev": float(rsi7.iloc[i - 1]) if pd.notna(rsi7.iloc[i - 1]) else 50.0,
        "atr": a,
        "atr_pct": (a / c * 100.0) if c > 0 else 0.0,
        "adx": float(adx.iloc[i]) if pd.notna(adx.iloc[i]) else 0.0,
        "vol_ratio": (float(df["volume"].iloc[i]) / vm) if vm > 0 else 1.0,
        "donchian_high_20": don_high,
        "donchian_low_20": don_low,
    }


def _oco_btc_symbol() -> str:
    with state_lock:
        for sym, cfg in PAIR_CONFIGS.items():
            if cfg.asset_class == "major":
                return sym
    return BTC_SYMBOL_KEY


def _oco_set_status(msg: str) -> None:
    global us_open_oco_last_status
    with state_lock:
        us_open_oco_last_status = msg
    print(f"[OCO-US] {msg}", flush=True)


def _oco_journal(event: str, **details) -> None:
    entry = {
        "ts": int(time.time()),
        "date_ny": str(details.pop("date_ny", "") or us_open_oco_state.get("date_ny") or ""),
        "event": event,
    }
    entry.update(details)
    with state_lock:
        us_open_oco_journal.append(entry)
        del us_open_oco_journal[:-200]


def _oco_save_state(new_state: dict) -> None:
    global us_open_oco_state
    with state_lock:
        us_open_oco_state = dict(new_state)
    save_daily_state()


def _oco_order_cloid(order: dict) -> str:
    info = order.get("info") or {}
    for key in ("cloid", "clientOrderId", "client_id"):
        val = order.get(key) or info.get(key)
        if val:
            return str(val)
    return ""


def _oco_open_orders(symbol: str):
    """Ordres ouverts ou None si lecture impossible (fail-closed)."""
    try:
        return _fetch_open_orders_safe(symbol)
    except Exception as e:
        print(f"[OCO-US] Lecture ordres ouverts impossible sur {symbol}: {e}", flush=True)
        return None


def _oco_cancel_order(symbol: str, order_id) -> bool:
    """Annule un ordre précis et vérifie sa disparition."""
    if not order_id:
        return True
    dex_key = _dex_key_for_symbol(symbol)
    params = {"dex": dex_key} if dex_key else {}
    try:
        try:
            call_with_429_retry(exchange.cancel_order, order_id, symbol, params=params, max_retries=2, base_delay=3.0)
        except TypeError:
            call_with_429_retry(exchange.cancel_order, order_id, symbol, max_retries=2, base_delay=3.0)
    except Exception as e:
        # Déjà déclenché/annulé côté exchange : la vérification tranche.
        print(f"[OCO-US] Annulation ordre {order_id} sur {symbol}: {e}", flush=True)
    orders = _oco_open_orders(symbol)
    if orders is None:
        return False
    return all(str(o.get("id") or "") != str(order_id) for o in orders)


def _oco_place_entry_order(symbol: str, side: str, amount: float, trigger: float, date_ny: str):
    """Ordre stop d'entrée (trigger market, non reduce-only).

    ccxt/Hyperliquid : type market + triggerPrice => ordre trigger
    isMarket, tpsl=sl des deux côtés (achat qui se déclenche en hausse,
    vente en baisse), prix borné par le slippage configuré.
    """
    order_side = "buy" if side == "long" else "sell"
    params = {
        "triggerPrice": float(trigger),
        "reduceOnly": False,
        "slippage": MARKET_SLIPPAGE,
        "clientOrderId": us_open_oco.client_order_id(date_ny, side),
    }
    dex_key = _dex_key_for_symbol(symbol)
    if dex_key:
        params["dex"] = dex_key
    resp = call_with_429_retry(
        exchange.create_order, symbol, "market", order_side, amount, float(trigger),
        params=params, max_retries=1, base_delay=2.0,
    )
    if not resp or (not resp.get("id") and not resp.get("info")):
        return None
    return resp.get("id")


def _oco_terminal(state: dict, status: str, reason: str, **details) -> dict:
    state = dict(state)
    state["status"] = status
    state["reason"] = reason
    state["closed_at_utc"] = pd.Timestamp.now("UTC").isoformat()
    _oco_journal(status, date_ny=state.get("date_ny"), reason=reason, **details)
    _oco_save_state(state)
    _oco_set_status(f"{state.get('date_ny')} {status} : {reason}")
    return state


def _oco_cancel_entries(state: dict) -> bool:
    symbol = str(state.get("symbol") or _oco_btc_symbol())
    ok = True
    for side in ("long", "short"):
        oid = ((state.get("sides") or {}).get(side) or {}).get("order_id")
        if oid and not _oco_cancel_order(symbol, oid):
            ok = False
    return ok


def _oco_handle_trigger(state: dict, pos: dict, free_usdc: float):
    """Position OCO constatée : annule l'autre côté, pose SL/TP, journalise.

    Retourne (state, total_open_positions). Si le SL exchange n'est pas
    confirmé, fermeture immédiate (même fail-safe que le pro).
    """
    global daily_trades
    symbol = str(state.get("symbol") or _oco_btc_symbol())
    side = str(pos.get("side") or "")
    sides = state.get("sides") or {}
    plan = sides.get(side) or {}
    if side not in ("long", "short") or not plan:
        _oco_set_status(f"Position {symbol} {side} sans plan OCO correspondant : aucune action OCO")
        return state, 1
    other = "short" if side == "long" else "long"
    other_oid = (sides.get(other) or {}).get("order_id")
    other_cancelled = _oco_cancel_order(symbol, other_oid) if other_oid else True
    if not other_cancelled:
        alert = f"🚨 OCO-US : ordre {other} non annulé après déclenchement {side} sur {symbol}, nouvelle tentative au prochain cycle"
        log_event(alert, is_trade=True)
        send_telegram_message(alert)

    entry = float(pos.get("entry_price") or plan.get("trigger") or 0.0)
    contracts = float(pos.get("contracts") or plan.get("amount") or 0.0)
    sl_price = _safe_price_precision(symbol, float(plan.get("stop") or 0.0))
    tp_price = _safe_price_precision(symbol, float(plan.get("tp") or 0.0))
    checked = place_protection_orders_checked(symbol, side, contracts, sl_price, tp_price, False)

    already_counted = str(state.get("status") or "") == "open"
    with state_lock:
        active_position_meta[symbol] = {
            "side": side,
            "entry_price": entry,
            "entry_bar_ts": int(time.time() * 1000),
            "peak_price": entry,
            "trough_price": entry,
            "peak_pnl_usdc": 0.0,
            "peak_net_pnl_usdc": 0.0,
            "trailing_active": False,
            "initial_sl_price": sl_price,
            "last_synced_sl": sl_price if checked.get("sl_ok") else None,
            "tp_price": tp_price,
            "source": "us_open_oco",
            "copy_coin": "",
            "copy_trader_address": "",
            "copy_risk_usdc": 0.0,
            "copy_exit_confirmations": 0,
            "pro_risk_usdc": 0.0,
            "oco_risk_usdc": float(plan.get("risk_usdc") or 0.0),
            "oco_date_ny": str(state.get("date_ny") or ""),
            "oco_trigger_price": float(plan.get("trigger") or 0.0),
            "oco_range_high": float(state.get("range_high") or 0.0),
            "oco_range_low": float(state.get("range_low") or 0.0),
        }
        if not already_counted:
            daily_trades += 1

    state = dict(state)
    state.update({
        "status": "open",
        "triggered_side": side,
        "triggered_at_utc": pd.Timestamp.now("UTC").isoformat(),
        "entry_price": entry,
        "contracts": contracts,
        "other_cancelled": bool(other_cancelled),
        "protections_ok": bool(checked.get("sl_ok")),
        "sl_order_id": checked.get("sl_order_id"),
        "tp_order_id": checked.get("tp_order_id"),
    })
    trigger_px = float(plan.get("trigger") or 0.0)
    slippage_pct = ((entry - trigger_px) / trigger_px * 100.0) if trigger_px > 0 else 0.0
    if side == "short":
        slippage_pct = -slippage_pct
    _oco_journal(
        "triggered", date_ny=state.get("date_ny"), side=side, symbol=symbol,
        range_high=state.get("range_high"), range_low=state.get("range_low"),
        trigger=trigger_px, entry_price=entry, slippage_pct=round(slippage_pct, 4),
        stop=sl_price, tp=tp_price, contracts=contracts,
        risk_usdc=float(plan.get("risk_usdc") or 0.0),
        other_cancelled=bool(other_cancelled), sl_ok=bool(checked.get("sl_ok")),
    )
    _oco_save_state(state)

    if REQUIRE_EXCHANGE_SL and PLACE_EXCHANGE_SL_TP and not checked.get("sl_ok"):
        alert = f"🚨 OCO-US SL exchange non confirmé sur {symbol} : fermeture immédiate de la position"
        print(alert, flush=True)
        log_event(alert, is_trade=True)
        send_telegram_message(alert)
        with state_lock:
            if symbol in active_position_meta:
                active_position_meta[symbol]["oco_exit_reason"] = "OCO_SL_NON_CONFIRME"
        close_position(
            symbol,
            {"side": side, "contracts": contracts, "entry_price": entry,
             "notional": contracts * entry},
            "OCO-US SL exchange non confirmé (fermeture de sécurité)",
            entry, 0.0, 0.0,
            int(time.time() * 1000), balance_hint=free_usdc,
        )
        remaining, read_ok = fetch_open_position_checked(symbol)
        if read_ok and not remaining:
            state = _oco_terminal(state, "closed", "SL exchange non confirmé, position fermée")
            return state, 0
        return state, 1

    msg = (
        f"⚡ OCO-US DÉCLENCHÉ {side.upper()} {symbol} @ {entry}$ "
        f"(trigger {trigger_px}$, range {state.get('range_low')}-{state.get('range_high')}) | "
        f"SL {sl_price}$ / TP {tp_price}$ | Risque {float(plan.get('risk_usdc') or 0.0):.2f} USDC"
    )
    log_event(msg, is_trade=True)
    send_telegram_message(msg)
    _oco_set_status(msg)
    return state, 1


def _oco_reconcile_closed(state: dict) -> dict:
    """Position OCO disparue et meta consommée : clôture journalisée."""
    last = None
    with state_lock:
        for row in reversed(trade_journal):
            if str(row.get("source") or "") == "us_open_oco":
                last = dict(row)
                break
    details = {}
    if last:
        details = {
            "net_usdc": last.get("net_usdc"),
            "r_multiple": last.get("r_multiple"),
            "exit_reason": last.get("exit_reason"),
            "exit_price": last.get("exit_price"),
        }
    return _oco_terminal(state, "closed", "position clôturée (SL/TP/sortie)", **details)


def execute_us_open_oco_cycle(
    now_utc: pd.Timestamp,
    equity_ref: float,
    free_usdc: float,
    used_margin_usdc: float,
    positions_snapshot,
    total_open_positions: int,
    daily_stop_active: bool,
):
    """Cycle OCO pré-ouverture US. positions_snapshot=None = lecture en
    échec : aucune pose, aucune clôture décidée, seules les annulations
    de sécurité (autre côté / expiration) sont tentées."""
    window = us_open_oco.session_window(now_utc)
    today_ny = window["date_ny"]
    with state_lock:
        state = dict(us_open_oco_state)
    state_date = str(state.get("date_ny") or "")
    status = str(state.get("status") or "")
    symbol = str(state.get("symbol") or _oco_btc_symbol())
    snapshot_failed = positions_snapshot is None
    snapshot = positions_snapshot or {}
    pos_btc = snapshot.get(symbol)

    # --- Gestion d'un état existant (même désactivé : on finit proprement)
    if status in ("pending", "triggered_unknown", "open"):
        expiry_passed = False
        exit_passed = False
        try:
            if state.get("expiry_utc"):
                expiry_passed = window["now_utc"] >= pd.Timestamp(state["expiry_utc"]).to_pydatetime()
            if state.get("exit_utc"):
                exit_passed = window["now_utc"] >= pd.Timestamp(state["exit_utc"]).to_pydatetime()
        except Exception:
            expiry_passed = bool(window["past_expiry"]) and state_date == today_ny
            exit_passed = bool(window["past_exit"]) and state_date == today_ny

        if snapshot_failed:
            # Fail-closed : on ne sait pas si un côté a déclenché. Si un
            # seul ordre d'entrée subsiste, l'autre a disparu (déclenché
            # ou rejeté) : annuler le survivant pour éviter un retournement.
            if status in ("pending", "triggered_unknown"):
                orders = _oco_open_orders(symbol)
                if orders is not None:
                    open_ids = {str(o.get("id") or "") for o in orders}
                    entry_ids = {
                        side: str(((state.get("sides") or {}).get(side) or {}).get("order_id") or "")
                        for side in ("long", "short")
                    }
                    present = [s for s, oid in entry_ids.items() if oid and oid in open_ids]
                    if expiry_passed:
                        if _oco_cancel_entries(state):
                            state = _oco_terminal(state, "expired", "expiration 10:30 NY (snapshot indisponible)")
                    elif len(present) == 1 and status == "pending":
                        survivor = present[0]
                        if _oco_cancel_order(symbol, entry_ids[survivor]):
                            state = dict(state)
                            state["status"] = "triggered_unknown"
                            _oco_journal("triggered_unknown", date_ny=state_date,
                                         reason="un ordre disparu, snapshot indisponible")
                            _oco_save_state(state)
                            _oco_set_status("Un ordre OCO a disparu, autre côté annulé, réconciliation au prochain snapshot")
            else:
                _oco_set_status("Position OCO ouverte, snapshot indisponible : protections exchange en place, aucune décision")
            return free_usdc, used_margin_usdc, max(total_open_positions, 1), positions_snapshot

        # Position d'un autre moteur/symbole pendant l'attente : exclusion.
        other_positions = [s for s in snapshot.keys() if s != symbol]
        with state_lock:
            meta_btc = dict(active_position_meta.get(symbol) or {})
            any_meta = bool(active_position_meta)
        if status in ("pending", "triggered_unknown") and (other_positions or (pos_btc and meta_btc and str(meta_btc.get("source") or "") != "us_open_oco")):
            if _oco_cancel_entries(state):
                state = _oco_terminal(state, "cancelled", "position d'un autre moteur (exclusion mutuelle)")
            else:
                _oco_set_status("Annulation OCO en échec (position autre moteur), nouvel essai au prochain cycle")
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        if status in ("pending", "triggered_unknown"):
            if pos_btc:
                state, total_open_positions = _oco_handle_trigger(state, pos_btc, free_usdc)
                snapshot = dict(snapshot)
                snapshot[symbol] = pos_btc
                return free_usdc, used_margin_usdc, total_open_positions, snapshot
            if daily_stop_active:
                if _oco_cancel_entries(state):
                    state = _oco_terminal(state, "cancelled", "stop journalier actif")
                return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
            if expiry_passed:
                if _oco_cancel_entries(state):
                    if status == "triggered_unknown":
                        sync_external_closures([symbol])
                        state = _oco_terminal(state, "closed_unknown", "déclenchement non confirmé avant expiration")
                    else:
                        state = _oco_terminal(state, "expired", "aucun déclenchement avant 10:30 NY")
                else:
                    _oco_set_status("Expiration OCO : annulation en échec, nouvel essai au prochain cycle")
                return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
            # Un ordre disparu sans position visible : déclenché puis clos
            # entre deux scans, ou rejeté. Annuler l'autre côté.
            orders = _oco_open_orders(symbol)
            if orders is not None and status == "pending":
                open_ids = {str(o.get("id") or "") for o in orders}
                entry_ids = [
                    str(((state.get("sides") or {}).get(side) or {}).get("order_id") or "")
                    for side in ("long", "short")
                ]
                present = [oid for oid in entry_ids if oid and oid in open_ids]
                if len(present) < len([oid for oid in entry_ids if oid]):
                    if _oco_cancel_entries(state):
                        state = dict(state)
                        state["status"] = "triggered_unknown"
                        _oco_journal("triggered_unknown", date_ny=state_date,
                                     reason="ordre d'entrée disparu sans position visible")
                        _oco_save_state(state)
                        _oco_set_status("Ordre OCO disparu sans position : autre côté annulé, réconciliation en cours")
                    return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
            _oco_set_status(
                f"En attente de cassure {symbol} : achat stop "
                f"{((state.get('sides') or {}).get('long') or {}).get('trigger')} / vente stop "
                f"{((state.get('sides') or {}).get('short') or {}).get('trigger')} (expire 10:30 NY)"
            )
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        # status == "open"
        if not pos_btc:
            if not meta_btc:
                state = _oco_reconcile_closed(state)
                return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
            _oco_set_status("Position OCO absente du snapshot, confirmation en cours (fail-closed)")
            return free_usdc, used_margin_usdc, max(total_open_positions, 1), positions_snapshot
        # Ré-essayer l'annulation de l'autre côté et les protections si besoin.
        if not state.get("other_cancelled"):
            other = "short" if str(state.get("triggered_side") or "") == "long" else "long"
            other_oid = ((state.get("sides") or {}).get(other) or {}).get("order_id")
            if not other_oid or _oco_cancel_order(symbol, other_oid):
                state = dict(state)
                state["other_cancelled"] = True
                _oco_save_state(state)
        # Re-vérification exchange à CHAQUE cycle : protections_ok figé à
        # la pose ne prouve rien ensuite (ordre annulé/expiré/stop-limit
        # traversé). Absent ou illisible => re-pose, et fermeture par le
        # fail-safe de _oco_handle_trigger si le SL n'est pas confirmé.
        sl_present = bool(state.get("protections_ok")) and verify_protection_order(
            symbol, state.get("sl_order_id"),
            float(((state.get("sides") or {}).get(str(state.get("triggered_side") or "")) or {}).get("stop") or 0.0),
        )
        if not meta_btc or not sl_present:
            if meta_btc and state.get("protections_ok"):
                alert = f"🚨 OCO-US : SL exchange introuvable sur {symbol} (position ouverte), re-pose/fermeture de sécurité"
                log_event(alert, is_trade=True)
                send_telegram_message(alert)
            state, total_open_positions = _oco_handle_trigger(state, pos_btc, free_usdc)
            if str(state.get("status") or "") != "open":
                return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        if exit_passed:
            side = str(pos_btc.get("side") or "")
            entry = float(pos_btc.get("entry_price") or 0.0)
            contracts = float(pos_btc.get("contracts") or 0.0)
            px_live = get_current_price(symbol, entry, fetch_ticker_allowed=True)
            if px_live <= 0 or entry <= 0 or contracts <= 0:
                _oco_set_status("Sortie horaire OCO : prix indisponible, nouvel essai au prochain cycle")
                return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
            if side == "long":
                real_pnl = (px_live - entry) * contracts
                pnl_pct = (px_live - entry) / entry * 100.0
            else:
                real_pnl = (entry - px_live) * contracts
                pnl_pct = (entry - px_live) / entry * 100.0
            with state_lock:
                if symbol in active_position_meta:
                    active_position_meta[symbol]["oco_exit_reason"] = "OCO_TIME_EXIT"
            line = close_position(
                symbol, pos_btc, "Sortie horaire OCO ouverture US (11:30 NY)",
                px_live, pnl_pct, real_pnl,
                int(time.time() * 1000), balance_hint=free_usdc,
            )
            print(f"[OCO-US] {line}", flush=True)
            remaining, read_ok = fetch_open_position_checked(symbol)
            if read_ok and not remaining:
                snapshot = dict(snapshot)
                snapshot.pop(symbol, None)
                state = _oco_reconcile_closed(state)
                return free_usdc, used_margin_usdc, max(0, total_open_positions - 1), snapshot
            _oco_set_status("Sortie horaire OCO non confirmée, nouvel essai au prochain cycle")
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        _oco_set_status(
            f"Position OCO {str(pos_btc.get('side') or '').upper()} {symbol} ouverte, "
            f"sortie forcée 11:30 NY"
        )
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

    # --- Pose du jour -----------------------------------------------------
    if not US_OPEN_OCO_ENABLED:
        _oco_set_status("Désactivé (US_OPEN_OCO_ENABLED=false)")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if DRY_RUN:
        _oco_set_status("DRY_RUN : aucun ordre OCO réel posé")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if state_date == today_ny and status:
        _oco_set_status(f"{today_ny} déjà traité ({status}) : 1 OCO/jour maximum")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if not window["is_weekday"]:
        _oco_set_status("Week-end NY : pas d'OCO ouverture US")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if snapshot_failed:
        _oco_set_status("Snapshot positions indisponible : pose OCO suspendue (fail-closed)")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if not window["in_placement_window"]:
        if window["now_utc"] < window["open_utc"]:
            _oco_set_status("En attente de l'ouverture US (9:30 NY)")
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        skipped = {
            "date_ny": today_ny, "symbol": symbol,
            "expiry_utc": window["expiry_utc"].isoformat(),
            "exit_utc": window["exit_utc"].isoformat(),
        }
        state = _oco_terminal(skipped, "skipped", "fenêtre de pose manquée (après 9:45 NY)")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

    def skip(reason: str):
        skipped = {
            "date_ny": today_ny, "symbol": symbol,
            "expiry_utc": window["expiry_utc"].isoformat(),
            "exit_utc": window["exit_utc"].isoformat(),
        }
        _oco_terminal(skipped, "skipped", reason)
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

    if daily_stop_active:
        return skip("stop journalier actif")
    with state_lock:
        any_meta = bool(active_position_meta)
    if total_open_positions >= 1 or snapshot or any_meta:
        return skip("position déjà ouverte (exclusion mutuelle, pas de cumul)")

    # Re-contrôle frais juste avant la pose (fail-closed).
    existing_pos, read_ok = fetch_open_position_checked(symbol)
    if not read_ok:
        _oco_set_status("Re-contrôle position impossible : pose OCO suspendue ce cycle (fail-closed)")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if existing_pos:
        return skip("position BTC déjà ouverte sur l'exchange")

    orders = _oco_open_orders(symbol)
    if orders is None:
        _oco_set_status("Lecture ordres ouverts impossible : pose OCO suspendue ce cycle (fail-closed)")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if orders:
        ours_today = []
        ours_old = []
        unknown = []
        for order in orders:
            parsed = us_open_oco.parse_client_order_id(_oco_order_cloid(order))
            if parsed and parsed["date_ny"] == today_ny:
                ours_today.append((order, parsed))
            elif parsed:
                ours_old.append((order, parsed))
            else:
                unknown.append(order)
        if unknown:
            return skip(f"{len(unknown)} ordre(s) ouvert(s) inconnu(s) sur {symbol} (fail-closed)")
        for order, _parsed in ours_old:
            _oco_cancel_order(symbol, order.get("id"))
        if ours_today:
            # État local perdu mais nos ordres du jour existent : adoption
            # si les deux côtés sont là, jamais de double pose.
            if len(ours_today) != 2:
                for order, _parsed in ours_today:
                    _oco_cancel_order(symbol, order.get("id"))
                return skip("ordre OCO du jour orphelin annulé (état local perdu)")
            sides = {}
            triggers = {}
            for order, parsed in ours_today:
                trig = _order_trigger_price(order)
                triggers[parsed["side"]] = trig
            range_high = triggers.get("long", 0.0) / (1.0 + us_open_oco.BREAKOUT_BUFFER_PCT / 100.0)
            range_low = triggers.get("short", 0.0) / (1.0 - us_open_oco.BREAKOUT_BUFFER_PCT / 100.0)
            for order, parsed in ours_today:
                side = parsed["side"]
                levels = us_open_oco.side_levels(side, range_high, range_low)
                amount = float(order.get("amount") or 0.0)
                sides[side] = {
                    **levels, "amount": amount,
                    "notional": amount * levels["trigger"],
                    "risk_usdc": amount * levels["risk_dist"],
                    "order_id": order.get("id"),
                    "cloid": _oco_order_cloid(order),
                }
            adopted = {
                "date_ny": today_ny, "status": "pending", "symbol": symbol,
                "range_high": range_high, "range_low": range_low,
                "sides": sides, "adopted_after_restart": True,
                "expiry_utc": window["expiry_utc"].isoformat(),
                "exit_utc": window["exit_utc"].isoformat(),
            }
            _oco_journal("adopted", date_ny=today_ny, range_high=range_high, range_low=range_low)
            _oco_save_state(adopted)
            _oco_set_status("Ordres OCO du jour retrouvés après redémarrage : adoptés, pas de double pose")
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        # Ordres anciens annulés : re-vérifier qu'il n'en reste aucun.
        orders = _oco_open_orders(symbol)
        if orders is None or orders:
            return skip("ordres OCO anciens non confirmés annulés (fail-closed)")

    # Range 8:30-9:30 NY sur bougies 1m.
    dex_key = _dex_key_for_symbol(symbol)
    try:
        candles = _fetch_ohlcv_safe(symbol, timeframe="1m", limit=90, dex_key=dex_key)
    except Exception as e:
        _oco_set_status(f"Bougies 1m indisponibles ({e}) : pose OCO suspendue ce cycle")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    rng = us_open_oco.range_from_candles(candles, window["range_start_utc"], window["open_utc"])
    if not rng:
        _oco_set_status("Range pré-ouverture incomplet : pose OCO suspendue ce cycle")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    range_high = float(rng["range_high"])
    range_low = float(rng["range_low"])

    last_close = float(candles[-1][4]) if candles else 0.0
    px_live = get_current_price(symbol, last_close, fetch_ticker_allowed=True)
    if px_live <= 0:
        _oco_set_status("Prix BTC indisponible : pose OCO suspendue ce cycle")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if not (range_low < px_live < range_high):
        return skip(f"cassure déjà partie avant la pose (prix {px_live:.2f} hors range {range_low:.2f}-{range_high:.2f})")

    equity = float(equity_ref or free_usdc or 0.0)
    cfg_sym = PAIR_CONFIGS.get(symbol)
    symbol_max_lev = get_max_leverage_for_symbol(symbol, cfg_sym) if cfg_sym else PRO_MAX_LEVERAGE
    eff_lev = int(max(1, min(float(PRO_MAX_LEVERAGE), float(symbol_max_lev))))
    notional_cap = min(float(MAX_OPEN_NOTIONAL_USDC), us_open_oco.MAX_NOTIONAL_USDC) \
        if float(MAX_OPEN_NOTIONAL_USDC or 0.0) > 0 else us_open_oco.MAX_NOTIONAL_USDC
    plan = us_open_oco.build_plan(range_high, range_low, equity, free_usdc, eff_lev, notional_cap)
    if not plan.get("ok"):
        return skip(f"dimensionnement refusé : {plan.get('reason')}")

    sides = {}
    for side in ("long", "short"):
        side_plan = dict(plan["sides"][side])
        trigger = _safe_price_precision(symbol, float(side_plan["trigger"]))
        stop = _safe_price_precision(symbol, float(side_plan["stop"]))
        amount = _safe_amount_precision(symbol, float(side_plan["amount"]))
        risk_dist = abs(trigger - stop)
        if amount <= 0 or risk_dist <= 0 or amount * trigger < us_open_oco.MIN_NOTIONAL_USDC:
            return skip(f"{side} : quantité/notionnel trop faible après arrondi")
        tp = trigger + us_open_oco.TP_R_MULTIPLE * risk_dist if side == "long" \
            else trigger - us_open_oco.TP_R_MULTIPLE * risk_dist
        side_plan.update({
            "trigger": trigger,
            "stop": stop,
            "tp": _safe_price_precision(symbol, tp),
            "amount": amount,
            "notional": amount * trigger,
            "risk_usdc": amount * risk_dist,
            "risk_dist": risk_dist,
            "order_id": None,
            "cloid": us_open_oco.client_order_id(today_ny, side),
        })
        sides[side] = side_plan

    set_initial_leverage(symbol, eff_lev)
    placed_ids = {}
    try:
        for side in ("long", "short"):
            oid = _oco_place_entry_order(
                symbol, side, float(sides[side]["amount"]),
                float(sides[side]["trigger"]), today_ny,
            )
            if not oid:
                raise RuntimeError(f"ordre {side} non confirmé")
            placed_ids[side] = oid
            sides[side]["order_id"] = oid
    except Exception as e:
        for side, oid in placed_ids.items():
            _oco_cancel_order(symbol, oid)
        failed = {
            "date_ny": today_ny, "symbol": symbol,
            "range_high": range_high, "range_low": range_low, "sides": sides,
            "expiry_utc": window["expiry_utc"].isoformat(),
            "exit_utc": window["exit_utc"].isoformat(),
        }
        _oco_terminal(failed, "failed", f"pose incomplète annulée : {e}")
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

    state = {
        "date_ny": today_ny,
        "status": "pending",
        "symbol": symbol,
        "range_high": range_high,
        "range_low": range_low,
        "range_width_pct": plan.get("range_width_pct"),
        "equity_ref": equity,
        "leverage": eff_lev,
        "sides": sides,
        "placed_at_utc": pd.Timestamp.now("UTC").isoformat(),
        "expiry_utc": window["expiry_utc"].isoformat(),
        "exit_utc": window["exit_utc"].isoformat(),
    }
    _oco_journal(
        "placed", date_ny=today_ny, symbol=symbol,
        range_high=range_high, range_low=range_low,
        long_trigger=sides["long"]["trigger"], short_trigger=sides["short"]["trigger"],
        long_stop=sides["long"]["stop"], short_stop=sides["short"]["stop"],
        long_tp=sides["long"]["tp"], short_tp=sides["short"]["tp"],
        long_amount=sides["long"]["amount"], short_amount=sides["short"]["amount"],
        risk_usdc=sides["long"]["risk_usdc"],
    )
    _oco_save_state(state)
    msg = (
        f"📌 OCO-US posé {symbol} range {range_low:.2f}-{range_high:.2f} | "
        f"achat stop {sides['long']['trigger']:.2f} (SL {sides['long']['stop']:.2f}, TP {sides['long']['tp']:.2f}) | "
        f"vente stop {sides['short']['trigger']:.2f} (SL {sides['short']['stop']:.2f}, TP {sides['short']['tp']:.2f}) | "
        f"risque ~{sides['long']['risk_usdc']:.2f} USDC, expire 10:30 NY"
    )
    log_event(msg, is_trade=True)
    send_telegram_message(msg)
    _oco_set_status(msg)

    # Déclenchement immédiat possible entre pose et ce contrôle.
    pos_now, read_ok = fetch_open_position_checked(symbol)
    if read_ok and pos_now:
        state, total_open_positions = _oco_handle_trigger(state, pos_now, free_usdc)
        snapshot = dict(snapshot)
        snapshot[symbol] = pos_now
        return free_usdc, used_margin_usdc, total_open_positions, snapshot
    return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot



def execute_preopen_bias_shadow_cycle(now_utc) -> None:
    """Variante biais 15h en ombre : journalise, ne trade JAMAIS.

    Évaluation 15:00-15:10 Paris (biais 14:30-15:00), entrée théorique
    15:00, stop bord opposé plancher 0,35 %, TP 2R, sortie 17:30.
    Idempotent par date Paris ; comparaison OCO réel à la clôture.
    """
    global preopen_bias_shadow_state, preopen_bias_shadow_last_status
    if not PREOPEN_BIAS_SHADOW_ENABLED:
        return
    window = preopen_bias_shadow.session_window(now_utc)
    if not window["is_weekday"]:
        return
    with state_lock:
        state = dict(preopen_bias_shadow_state)
    symbol = _oco_btc_symbol()
    dex_key = _dex_key_for_symbol(symbol)

    # Position ombre ouverte : mise à jour simulée sur bougies 1m.
    if state.get("status") == "open":
        try:
            candles = _fetch_ohlcv_safe(symbol, timeframe="1m", limit=240, dex_key=dex_key)
        except Exception:
            return
        decision = pd.Timestamp(state["decision_utc"]).to_pydatetime()
        exit_dt = pd.Timestamp(state["exit_utc"]).to_pydatetime()
        closed = preopen_bias_shadow.update_shadow(
            state, candles, decision, exit_dt, window["now_utc"])
        if closed:
            with state_lock:
                closed["oco_comparison"] = preopen_bias_shadow.compare_with_oco(
                    closed, list(us_open_oco_journal))
                preopen_bias_shadow_journal.append(closed)
                del preopen_bias_shadow_journal[:-200]
                preopen_bias_shadow_state = {"date_paris": state["date_paris"],
                                             "status": "closed"}
                preopen_bias_shadow_last_status = (
                    f"Biais 15h ombre {closed['side']} clos {closed['reason']} "
                    f"{closed['r']:+.2f}R (comparaison OCO journalisée)")
            save_daily_state()
            print(f"[BIAIS15H-OMBRE] {preopen_bias_shadow_last_status}", flush=True)
        return

    if not window["in_decision_window"]:
        return
    if state.get("date_paris") == window["date_paris"]:
        return  # déjà évalué aujourd'hui (idempotence redémarrage)
    try:
        candles = _fetch_ohlcv_safe(symbol, timeframe="1m", limit=90, dex_key=dex_key)
    except Exception as e:
        print(f"[BIAIS15H-OMBRE] Bougies indisponibles: {e}", flush=True)
        return
    m15 = _pro_tf_snapshot(symbol, "15m", 140) or {}
    bias = preopen_bias_shadow.evaluate_bias(
        candles, window["bias_start_utc"], window["decision_utc"],
        rsi7_15m=m15.get("rsi7"), adx_15m=m15.get("adx"))
    if bias is None:
        print("[BIAIS15H-OMBRE] Couverture 14:30-15:00 insuffisante, pas d'évaluation", flush=True)
        return
    entry = {"ts": int(time.time()), "date_paris": window["date_paris"],
             "event": "bias_evaluated", **{k: bias[k] for k in
             ("side", "score", "votes", "slope_pct", "rsi7_15m", "adx_15m",
              "range_high", "range_low", "entry")}}
    with state_lock:
        preopen_bias_shadow_journal.append(entry)
        del preopen_bias_shadow_journal[:-200]
        if bias["side"]:
            pos = preopen_bias_shadow.open_shadow(window["date_paris"], bias)
            pos["decision_utc"] = window["decision_utc"].isoformat()
            pos["exit_utc"] = window["exit_utc"].isoformat()
            preopen_bias_shadow_state = pos
            preopen_bias_shadow_last_status = (
                f"Biais 15h ombre {bias['side']} score {bias['score']} "
                f"entrée théorique {bias['entry']:.2f} stop {bias['stop']:.2f} "
                f"TP {bias['tp']:.2f} (aucun ordre réel)")
        else:
            preopen_bias_shadow_state = {"date_paris": window["date_paris"],
                                         "status": "neutral"}
            preopen_bias_shadow_last_status = (
                f"Biais 15h ombre neutre score {bias['score']} : aucun trade simulé")
    save_daily_state()
    print(f"[BIAIS15H-OMBRE] {preopen_bias_shadow_last_status}", flush=True)


def execute_shadow_momentum_cycle() -> None:
    """Variante momentum en ombre : évalue et journalise, ne trade jamais.

    Tourne à chaque scan, indépendamment des positions réelles et des
    stops journaliers : c'est un instrument de mesure, pas un trader.
    """
    global shadow_last_status
    symbols = [
        s for s in cryptos
        if (PAIR_CONFIGS.get(s) and PAIR_CONFIGS[s].asset_class in ("major", "gold"))
    ]
    statuses = []
    for symbol in symbols:
        d1 = _pro_tf_snapshot(symbol, "1d", 300)
        h4 = _pro_tf_snapshot(symbol, "4h", 240)
        m15 = _pro_tf_snapshot(symbol, "15m", 140)
        if not d1 or not h4 or not m15:
            continue
        bar_ts = int(m15.get("bar_ts") or 0)
        with state_lock:
            pos = shadow_positions.get(symbol)
        if pos:
            closed = shadow_momentum.update_shadow_position(pos, m15)
            with state_lock:
                if closed:
                    shadow_journal.append(closed)
                    shadow_positions.pop(symbol, None)
                    print(
                        f"[OMBRE] {symbol} {closed['side']} clos {closed['reason']} "
                        f"{closed['r']:+.2f}R (entrée {closed['entry']:.2f} → {closed['exit']:.2f})",
                        flush=True,
                    )
                else:
                    shadow_positions[symbol] = pos
            statuses.append(f"{symbol} position ombre {pos['side']} en cours")
            continue
        sig = shadow_momentum.evaluate_shadow_signal(d1, h4, m15)
        if sig.get("side"):
            new_pos = shadow_momentum.open_shadow_position(symbol, sig, bar_ts)
            with state_lock:
                shadow_positions[symbol] = new_pos
            print(
                f"[OMBRE] {symbol} entrée simulée {sig['side']} @ {sig['entry']:.2f} "
                f"(SL {sig['sl']:.2f}, TP {sig['tp']:.2f})",
                flush=True,
            )
            statuses.append(f"{symbol} entrée ombre {sig['side']}")
        else:
            reasons = " ; ".join(sig.get("blocked_by") or ["aucune condition"])
            statuses.append(f"{symbol} : {reasons}")
    with state_lock:
        shadow_last_status = " | ".join(statuses)


def execute_pro_scalping_cycle(
    now_utc: pd.Timestamp,
    equity_ref: float,
    free_usdc: float,
    used_margin_usdc: float,
    positions_snapshot: dict,
    total_open_positions: int,
    daily_stop_active: bool,
):
    """Scalping pro autonome : ne trade que flat, après le cycle copy.

    Le copy garde la priorité (il tourne avant). Mêmes garde-fous que le
    copy : risque par trade, stop exchange vérifié à l'entrée (échec =
    fermeture immédiate), limites journalières, une seule position.
    """
    global pro_last_status
    if not PRO_SCALPING_ENABLED:
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if daily_stop_active:
        with state_lock:
            pro_last_status = "Stop journalier actif"
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
    if total_open_positions >= 1:
        with state_lock:
            pro_last_status = "1 trade déjà actif (pas de 2e trade)"
        return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

    equity = float(equity_ref or free_usdc or 0.0)
    symbols = [
        s for s in cryptos
        if (PAIR_CONFIGS.get(s) and PAIR_CONFIGS[s].asset_class in ("major", "gold"))
    ]
    for symbol in symbols:
        with state_lock:
            last_close_sec = float(last_close_epoch_sec.get(symbol) or 0.0)
        if PRO_COOLDOWN_SECONDS > 0 and last_close_sec > 0 and (time.time() - last_close_sec) < PRO_COOLDOWN_SECONDS:
            continue
        d1 = _pro_tf_snapshot(symbol, "1d", 300)
        h4 = _pro_tf_snapshot(symbol, "4h", 240)
        m15 = _pro_tf_snapshot(symbol, "15m", 140)
        if not d1 or not h4 or not m15:
            print(f"[PRO] {symbol} : données insuffisantes (1d/4h/15m)", flush=True)
            continue
        cfg_sym = PAIR_CONFIGS.get(symbol)
        sig = evaluate_pro_signal(
            d1, h4, m15, asset_class=cfg_sym.asset_class if cfg_sym else None
        )
        with state_lock:
            pro_last_eval[symbol] = {
                "bias": sig.get("bias"),
                "side": sig.get("side"),
                "blocked_by": list(sig.get("blocked_by") or []),
                "sl_pct": float(sig.get("sl_pct") or 0.0),
                "bar_ts": int(m15.get("bar_ts") or 0),
            }

        # Garde « signal complet nouveau » : après un stop perdant, la
        # re-entrée dans le même sens exige que les conditions aient été
        # observées non remplies sur REARM_RESET_BARS bougies 15m
        # clôturées consécutives, puis à nouveau remplies. Pas de délai
        # fixe (décision utilisateur).
        with state_lock:
            allowed, new_rearm = rearm_update(
                pro_rearm_state.get(symbol), sig.get("side"), int(m15.get("bar_ts") or 0)
            )
            pro_rearm_state[symbol] = new_rearm

        if not sig.get("side"):
            reasons = " ; ".join(sig.get("blocked_by") or ["aucune condition"])
            with state_lock:
                pro_last_status = f"{symbol} : {reasons}"
            print(f"[PRO] {symbol} pas de trade — {reasons}", flush=True)
            continue
        if not allowed:
            msg = (
                f"{symbol} : re-entrée {sig.get('side')} bloquée — signal pas encore "
                f"réinitialisé après le stop (nouveau signal complet requis)"
            )
            with state_lock:
                pro_last_status = msg
            print(f"[PRO] {msg}", flush=True)
            continue

        side = str(sig["side"])
        sl_pct = float(sig["sl_pct"])
        tp_pct = float(sig["tp_pct"])
        px_live = get_current_price(symbol, m15.get("close"), fetch_ticker_allowed=True)
        if px_live <= 0:
            continue
        risk_notional = compute_risk_notional(equity, PRO_RISK_PCT_PER_TRADE, sl_pct, MAX_OPEN_NOTIONAL_USDC)
        if risk_notional < COPY_MIN_DELTA_USDC:
            print(f"[PRO] {symbol} notionnel trop faible ({risk_notional:.2f} USDC)", flush=True)
            continue
        cfg_s = PAIR_CONFIGS.get(symbol)
        symbol_max_lev = get_max_leverage_for_symbol(symbol, cfg_s) if cfg_s else PRO_MAX_LEVERAGE
        eff_lev = int(max(1, min(float(PRO_MAX_LEVERAGE), float(symbol_max_lev))))
        amt = _safe_amount_precision(symbol, risk_notional / px_live)
        if amt <= 0:
            continue
        actual_notional = amt * px_live
        req_margin = actual_notional / eff_lev
        if free_usdc < req_margin:
            print(f"[PRO] {symbol} marge insuffisante ({free_usdc:.2f} < {req_margin:.2f})", flush=True)
            continue
        risk_usdc = equity * PRO_RISK_PCT_PER_TRADE / 100.0
        if not DRY_RUN:
            set_initial_leverage(symbol, eff_lev)
        now_bar_ts = int(pd.Timestamp.now("UTC").timestamp() * 1000)
        ok_open, msg_open, free_usdc, total_open_positions, used_margin_usdc = open_position_with_side(
            symbol=symbol,
            chosen_side=side,
            amount=amt,
            required_margin=req_margin,
            live_price=px_live,
            eff_leverage=eff_lev,
            spot_mode=False,
            sl_dist_ratio=sl_pct / 100.0,
            tp_dist_ratio=tp_pct / 100.0,
            current_bar_ts=now_bar_ts,
            free_usdc=free_usdc,
            used_margin_usdc=used_margin_usdc,
            total_open_positions=total_open_positions,
            is_copy_trade=False,
            is_pro_trade=True,
            max_loss_usdc=risk_usdc,
        )
        status_line = (
            f"[PRO] Signal {side.upper()} {symbol} @ {px_live:.2f} | SL {sl_pct:.2f} % TP {tp_pct:.2f} % | "
            f"Notionnel {actual_notional:.2f} USDC @ {eff_lev}x | Risque max {risk_usdc:.2f} USDC | {msg_open}"
        )
        with state_lock:
            pro_last_status = status_line
        print(status_line, flush=True)
        if ok_open:
            with state_lock:
                meta = active_position_meta.setdefault(symbol, {})
                meta["source"] = "pro"
                meta["pro_risk_usdc"] = float(risk_usdc)
                meta["pro_sl_pct"] = float(sl_pct)
                meta["pro_tp_pct"] = float(tp_pct)
                meta["pro_peak_r"] = 0.0
            save_daily_state()
            refreshed_snapshot = fetch_positions_snapshot()
            if refreshed_snapshot is not None:
                positions_snapshot = refreshed_snapshot
                total_open_positions = len(positions_snapshot)
            else:
                total_open_positions = max(total_open_positions, 1)
        break  # une seule entrée par cycle

    return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot


def execute_copy_trading_cycle(
    now_utc: pd.Timestamp,
    equity_ref: float,
    free_usdc: float,
    used_margin_usdc: float,
    positions_snapshot: dict,
    total_open_positions: int,
    daily_stop_active: bool,
):
    global copy_active_target, copy_last_status, copy_last_targets, copy_active_asset_mode

    asset_mode = get_active_copy_asset_mode(now_utc)
    with state_lock:
        copy_active_asset_mode = asset_mode
        enabled = COPY_TRADING_ENABLED
        override_addr = COPY_OVERRIDE_TARGET

    # Copy désactivé mais position copiée encore ouverte : mode gestion
    # seule — la sortie synchronisée continue (sinon la position serait
    # orpheline : plus aucune sortie sur décision du trader), mais aucune
    # nouvelle entrée n'est prise.
    manage_only = False
    if not enabled:
        with state_lock:
            has_open_copy = any(s in positions_snapshot for s in copy_opened_symbols)
        if not has_open_copy:
            with state_lock:
                copy_last_status = f"Désactivé (mode {asset_mode})"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        manage_only = True
        with state_lock:
            copy_last_status = "Copy désactivé : gestion de la position copiée ouverte (sortie synchronisée)"

    equity = float(equity_ref or free_usdc or 0.0)

    try:
        res = compute_copy_targets(
            my_equity_usdc=equity,
            max_leverage_cap=float(COPY_MAX_LEVERAGE),
            max_notional_cap=float(MAX_OPEN_NOTIONAL_USDC),
            allowed_asset=asset_mode,
            target_address=override_addr or None,
            any_asset=False,
        )
        with state_lock:
            copy_active_target = res.get("trader_info") or (
                {"address": res.get("target_address"), "specialty": asset_mode} if res.get("target_address") else None
            )
            copy_last_targets = res.get("targets") or {}

        targets = res.get("targets") or {}
        target_info = next(iter(targets.values()), None) if targets else None

        # --- 1) Sortie synchronisée : le trader décide de la sortie ---
        with state_lock:
            copy_symbols = [s for s in copy_opened_symbols if s in positions_snapshot]
        for sym in copy_symbols:
            pos = positions_snapshot.get(sym) or {}
            bot_side = str(pos.get("side") or "")
            with state_lock:
                meta = dict(active_position_meta.get(sym) or {})
            copy_coin = str(meta.get("copy_coin") or "")
            # Sortie synchronisée jugée sur le trader à l'origine de la copie :
            # en mode ALL, l'autre trader peut ouvrir une position plus grosse
            # sans que cela signifie que « notre » trader est sorti.
            trader_same_side = trader_holds_same_side(
                res.get("positions_by_trader") or {},
                str(meta.get("copy_trader_address") or ""),
                copy_coin,
                bot_side,
            )
            new_count, should_exit = exit_confirmation_step(
                int(meta.get("copy_exit_confirmations") or 0),
                trader_same_side,
                COPY_EXIT_CONFIRMATIONS,
            )
            with state_lock:
                if sym in active_position_meta:
                    active_position_meta[sym]["copy_exit_confirmations"] = new_count
            if trader_same_side:
                continue
            print(
                f"[COPY] Trader absent/retourné sur {copy_coin or sym} : confirmation {new_count}/{COPY_EXIT_CONFIRMATIONS}",
                flush=True,
            )
            if not should_exit:
                continue
            entry = float(pos.get("entry_price") or 0.0)
            contracts = float(pos.get("contracts") or 0.0)
            px_live = get_current_price(sym, entry, fetch_ticker_allowed=True)
            if px_live <= 0 or entry <= 0 or contracts <= 0:
                continue
            if bot_side == "long":
                real_pnl = (px_live - entry) * contracts
                pnl_pct = (px_live - entry) / entry * 100.0
            else:
                real_pnl = (entry - px_live) * contracts
                pnl_pct = (entry - px_live) / entry * 100.0
            now_bar_ts = int(pd.Timestamp.now("UTC").timestamp() * 1000)
            line = close_position(
                sym,
                pos,
                "Sortie synchronisée (trader sorti ou retourné)",
                px_live,
                pnl_pct,
                real_pnl,
                now_bar_ts,
                balance_hint=free_usdc,
            )
            print(f"[COPY] {line}", flush=True)
            refreshed_snapshot = fetch_positions_snapshot()
            if refreshed_snapshot is not None:
                positions_snapshot = refreshed_snapshot
                total_open_positions = len(positions_snapshot)
            else:
                total_open_positions = max(total_open_positions, 1)
            free_usdc, _total_now = get_free_and_total_usdc()
            used_margin_usdc = max(0.0, equity - free_usdc) if equity > 0 else used_margin_usdc
            with state_lock:
                copy_last_status = f"Sortie synchronisée sur {sym} (mode {asset_mode})"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        # --- 2) Entrées : seulement si flat et stop journalier inactif ---
        if manage_only:
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        if daily_stop_active:
            with state_lock:
                copy_last_status = "Stop journalier actif (sorties synchronisées maintenues)"
            print("[COPY] Entrées en pause : stop journalier actif", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        if total_open_positions >= 1:
            with state_lock:
                copy_last_status = f"Mode {asset_mode} | 1 trade déjà actif (pas de 2e trade)"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        if not res.get("ok") or not target_info:
            reason_txt = res.get("reason") or "En attente cible"
            with state_lock:
                copy_last_status = reason_txt
            print(f"[COPY] {reason_txt}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        coin_val = str(target_info.get("coin") or "")
        if not is_coin_allowed_for_copy(coin_val, now_utc):
            with state_lock:
                copy_last_status = f"Coin {coin_val} hors planning {asset_mode}"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        target_sym = resolve_symbol_for_coin(coin_val, str(target_info.get("dex") or ""))
        if not target_sym or is_spot_symbol(target_sym):
            with state_lock:
                copy_last_status = f"Symbole introuvable pour {coin_val}"
            print(f"[COPY] Symbole introuvable pour {coin_val}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        cfg_s = ensure_copy_pair_config(target_sym, coin_val)
        # Le planning de copie est gouverné par is_coin_allowed_for_copy
        # (vérifié ci-dessus), pas par le planning du scalping autonome :
        # en mode ALL, le BTC est copiable en semaine et l'or le week-end.
        if cfg_s is None:
            with state_lock:
                copy_last_status = f"{target_sym} hors fenêtre de trading"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        px_live = get_current_price(target_sym, target_info.get("reference_price"), fetch_ticker_allowed=True)
        if px_live <= 0:
            with state_lock:
                copy_last_status = f"Prix indisponible sur {target_sym}"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        # Garde anti-entrée en retard : ne pas copier une position déjà partie.
        deviation = entry_deviation_pct(px_live, float(target_info.get("entry_price") or 0.0))
        if deviation is not None and deviation > COPY_MAX_ENTRY_DEVIATION_PCT:
            msg = (
                f"Entrée refusée sur {coin_val} : prix déjà à {deviation:.2f} % de l'entrée du trader "
                f"(max {COPY_MAX_ENTRY_DEVIATION_PCT:.2f} %)"
            )
            with state_lock:
                copy_last_status = msg
            print(f"[COPY] {msg}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        # Anti-re-copie : ne jamais re-copier une position de trader déjà
        # stoppée en copie (même trader, coin, sens, entrée proche).
        trader_addr_now = str(res.get("target_address") or "")
        target_entry_now = float(target_info.get("entry_price") or 0.0)
        target_side_now = str(target_info.get("side") or "")
        with state_lock:
            already_stopped = any(
                sp.get("trader") == trader_addr_now
                and str(sp.get("coin") or "").upper() == coin_val.upper()
                and sp.get("side") == target_side_now
                and target_entry_now > 0
                and abs(float(sp.get("entry_price") or 0.0) - target_entry_now) / target_entry_now <= 0.005
                for sp in stopped_copy_positions
            )
        if already_stopped:
            msg = (
                f"Entrée refusée sur {coin_val} : position du trader déjà stoppée en copie "
                f"(pas de re-copie de la même position)"
            )
            with state_lock:
                copy_last_status = msg
            print(f"[COPY] {msg}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        # Taille : proportionnelle au trader, plafonnée par le risque par trade.
        desired_notional = float(target_info.get("desired_notional") or 0.0)
        risk_notional = compute_risk_notional(
            equity, COPY_RISK_PCT_PER_TRADE, COPY_SL_PCT, MAX_OPEN_NOTIONAL_USDC
        )
        notional = min(desired_notional, risk_notional) if risk_notional > 0 else desired_notional
        if notional < COPY_MIN_DELTA_USDC:
            with state_lock:
                copy_last_status = (
                    f"Notionnel copié trop faible ({notional:.2f} USDC) : "
                    f"proportionnel {desired_notional:.2f}, risque {risk_notional:.2f}"
                )
            print(f"[COPY] {copy_last_status}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        symbol_max_lev = get_max_leverage_for_symbol(target_sym, cfg_s)
        eff_lev = int(max(1, min(
            float(target_info.get("leverage") or COPY_MAX_LEVERAGE),
            float(COPY_MAX_LEVERAGE),
            float(symbol_max_lev),
        )))
        # Ceinture de sécurité : la marge requise ne doit jamais dépasser
        # 95 % du solde libre perp, quelle que soit l'équité de référence.
        notional = min(notional, free_usdc * eff_lev * 0.95)
        amt = _safe_amount_precision(target_sym, notional / px_live)
        if amt <= 0:
            with state_lock:
                copy_last_status = f"Quantité arrondie à 0 sur {target_sym}"
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot
        actual_notional = amt * px_live
        req_margin = actual_notional / eff_lev
        if free_usdc < req_margin:
            with state_lock:
                copy_last_status = f"Marge insuffisante ({free_usdc:.2f} < {req_margin:.2f} USDC)"
            print(f"[COPY] {copy_last_status}", flush=True)
            return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

        risk_usdc = equity * COPY_RISK_PCT_PER_TRADE / 100.0
        if not DRY_RUN:
            set_initial_leverage(target_sym, eff_lev)
        now_bar_ts = int(pd.Timestamp.now("UTC").timestamp() * 1000)
        sl_ratio = max(0.0005, COPY_SL_PCT / 100.0)
        ok_open, msg_open, free_usdc, total_open_positions, used_margin_usdc = open_position_with_side(
            symbol=target_sym,
            chosen_side=str(target_info.get("side") or "long"),
            amount=amt,
            required_margin=req_margin,
            live_price=px_live,
            eff_leverage=eff_lev,
            spot_mode=False,
            sl_dist_ratio=sl_ratio,
            tp_dist_ratio=sl_ratio * 2.0,
            current_bar_ts=now_bar_ts,
            free_usdc=free_usdc,
            used_margin_usdc=used_margin_usdc,
            total_open_positions=total_open_positions,
            is_copy_trade=True,
            max_loss_usdc=risk_usdc,
            copy_coin=coin_val,
            copy_trader_address=str(target_info.get("trader_address") or res.get("target_address") or ""),
        )
        if ok_open:
            print(msg_open, flush=True)
            refreshed_snapshot = fetch_positions_snapshot()
            if refreshed_snapshot is not None:
                positions_snapshot = refreshed_snapshot
                total_open_positions = len(positions_snapshot)
            else:
                total_open_positions = max(total_open_positions, 1)

        short_addr = (res.get("target_address") or "")[:10]
        raw_cnt = res.get("raw_positions_count", 0)
        raw_coins_txt = ",".join(res.get("raw_coins") or []) or "-"
        status_line = (
            f"Mode {asset_mode} -> {short_addr}... | "
            f"Pos cibles wallet: {raw_cnt} ({raw_coins_txt}) | "
            f"Notionnel visé: {actual_notional:.2f} USDC @ {eff_lev}x | Risque max: {risk_usdc:.2f} USDC"
        )
        with state_lock:
            copy_last_status = status_line
        print(f"[COPY] {status_line}", flush=True)

    except Exception as e:
        with state_lock:
            copy_last_status = f"Erreur: {e}"
        print(f"⚠️ [COPY] Erreur copy-trading: {e}", flush=True)

    return free_usdc, used_margin_usdc, total_open_positions, positions_snapshot

def check_signal(symbol, free_usdc, equity_ref=None, daily_stop_active=False, total_open_positions=0, positions_snapshot=None, used_margin_usdc=0.0):
    analysis = {
        "symbol": symbol,
        "status": "Erreur",
        "price": None,
        "rsi": None,
        "vol_ratio": None,
        "atr_pct": None,
        "adx": None,
        "ema9": None,
        "ema21": None,
        "ema50": None,
        "setup": "Aucun",
        "detail": "",
    }
    try:
        with state_lock:
            cfg = PAIR_CONFIGS.get(symbol) or next(iter(PAIR_CONFIGS.values()))
            has_dry_pos = symbol in dry_run_positions
            has_meta_pos = symbol in active_position_meta
            copy_enabled_now = COPY_TRADING_ENABLED

        now_utc_ts = pd.Timestamp.now("UTC")
        sched_ok, sched_reason = is_pair_allowed_for_schedule(cfg, now_utc_ts)
        utc_win_ok = is_within_utc_window(int(now_utc_ts.hour), cfg.utc_start_hour, cfg.utc_end_hour)

        # Meta incluse (fail-closed) : snapshot vide mais position connue
        # en mémoire = position ouverte, jamais une nouvelle entrée.
        has_open_pos = bool((positions_snapshot or {}).get(symbol)) or has_dry_pos or has_meta_pos

        if not cfg.enabled and not has_open_pos:
            line = f"⏸️ Paire désactivée ({symbol})"
            analysis["status"] = "Désactivée"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if not has_open_pos and (not sched_ok or not utc_win_ok):
            line = f"🕒 Hors fenêtre ({symbol}) — {sched_reason}"
            analysis["status"] = "Hors fenêtre"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        ensure_markets_loaded()
        if not DRY_RUN and symbol not in exchange.markets:
            line = f"⚠️ Marché {symbol} absent sur Hyperliquid"
            analysis["status"] = "Marché absent"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        spot_mode = is_spot_symbol(symbol)
        eff_leverage = 1 if spot_mode else get_max_leverage_for_symbol(symbol, cfg)
        dex_key = _dex_key_for_symbol(symbol)
        min_bars_req = 10 if dex_key else 20

        ohlcv_base = _fetch_ohlcv_safe(symbol, timeframe=cfg.base_tf, limit=120, dex_key=dex_key)
        if not ohlcv_base or len(ohlcv_base) < min_bars_req:
            got_len = len(ohlcv_base) if ohlcv_base else 0
            line = f"❌ Pas assez de données ({cfg.base_tf}: {got_len}/{min_bars_req}) pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        df_base = pd.DataFrame(ohlcv_base, columns=["timestamp", "open", "high", "low", "close", "volume"])

        time.sleep(0.2)
        ohlcv_htf = _fetch_ohlcv_safe(symbol, timeframe=cfg.htf_tf, limit=cfg.htf_ema_period + 20, dex_key=dex_key)
        if not ohlcv_htf or len(ohlcv_htf) < 3:
            df_htf = df_base.copy()
        else:
            df_htf = pd.DataFrame(ohlcv_htf, columns=["timestamp", "open", "high", "low", "close", "volume"])

        df = compute_scalping_indicators(df_base, df_htf, cfg)

        closed = df.iloc[-2]
        current_bar_ts = int(df.iloc[-1]["timestamp"])
        forming_close = float(df.iloc[-1]["close"])
        closed_price = float(closed["close"])

        live_price = get_current_price(symbol, forming_close, fetch_ticker_allowed=True if has_open_pos else False)

        atr = float(closed["ATR_14"]) if pd.notna(closed["ATR_14"]) and float(closed["ATR_14"]) > 0 else max(closed_price * 0.0012, 0.01)
        rsi7 = float(closed["RSI_7"]) if pd.notna(closed["RSI_7"]) else 50.0
        adx = float(closed["ADX_14"]) if pd.notna(closed["ADX_14"]) else 0.0
        vol_ratio = float(closed["VOL_RATIO"]) if pd.notna(closed["VOL_RATIO"]) else 1.0
        ema9 = float(closed["EMA_9"])
        ema21 = float(closed["EMA_21"])
        ema50 = float(closed["EMA_50"])

        if closed_price <= 0 or live_price <= 0:
            line = f"⚠️ Prix invalide pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        atr_pct = atr / closed_price
        sl_dist_ratio = cfg.atr_sl_mult * atr_pct
        tp_dist_ratio = cfg.atr_tp_mult * atr_pct

        analysis.update({
            "price": round(live_price, 4),
            "rsi": round(rsi7, 1),
            "vol_ratio": round(vol_ratio, 2),
            "atr_pct": round(atr_pct * 100, 2),
            "adx": round(adx, 1),
            "ema9": round(ema9, 4),
            "ema21": round(ema21, 4),
            "ema50": round(ema50, 4),
        })

        pos = get_open_position(symbol, current_price=live_price, snapshot=positions_snapshot, leverage=eff_leverage)

        if pos:
            entry = float(pos["entry_price"])
            side = pos["side"]
            contracts = float(pos.get("contracts") or 0.0)
            pnl_pct = float(pos["pnl_pct"])
            real_pnl_usdc = float(pos["pnl_usdc"])
            _, _, _, _, est_roundtrip_fees = compute_notional_net_pnl(pos, real_pnl_usdc, cfg)

            est_fees_usdc = max(0.001, est_roundtrip_fees)
            projected_net_pnl_usdc = real_pnl_usdc - est_fees_usdc
            min_net_exit_req = max(0.002, MIN_NET_PROFIT_EXIT_USDC)
            min_trail_activation_net = max(min_net_exit_req, MIN_TRAILING_ACTIVATION_NET_USDC)

            # Une position copiée dont le coin reste copiable (mode ALL :
            # or et BTC tous les jours) n'est jamais fermée pour « hors
            # fenêtre » du planning autonome : sa sortie est synchronisée
            # sur le trader, avec le stop exchange en sécurité.
            with state_lock:
                _meta_ww = dict(active_position_meta.get(symbol) or {})
                _is_copied_ww = symbol in copy_opened_symbols or str(_meta_ww.get("source") or "") == "copy"
            _copy_coin_ww = str(_meta_ww.get("copy_coin") or symbol.split("/")[0].split("-")[-1])
            _copy_window_ok = _is_copied_ww and is_coin_allowed_for_copy(_copy_coin_ww, now_utc_ts)
            if CLOSE_WRONG_WINDOW_POSITIONS and (not sched_ok or not utc_win_ok) and not _copy_window_ok:
                line = close_position(
                    symbol,
                    pos,
                    f"Hors fenêtre ({sched_reason or 'horaire'})",
                    live_price,
                    pnl_pct,
                    real_pnl_usdc,
                    current_bar_ts,
                    balance_hint=free_usdc,
                )
                analysis["status"] = "Clôturée (Hors fenêtre)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            usdc_sl_px = compute_usdc_sl_price(side, entry, contracts, MAX_LOSS_PER_TRADE_USDC)
            default_init_sl = usdc_sl_px if MAX_LOSS_PER_TRADE_USDC > 0 else (
                entry * (1.0 - sl_dist_ratio) if side == "long" else entry * (1.0 + sl_dist_ratio)
            )
            with state_lock:
                meta = active_position_meta.setdefault(symbol, {
                    "side": side,
                    "entry_price": entry,
                    "entry_bar_ts": current_bar_ts,
                    "peak_price": entry,
                    "trough_price": entry,
                    "peak_pnl_usdc": max(0.0, real_pnl_usdc),
                    "peak_net_pnl_usdc": max(0.0, projected_net_pnl_usdc),
                    "trailing_active": False,
                    "initial_sl_price": default_init_sl,
                    "last_synced_sl": None,
                })
                entry_bar_ts = meta.get("entry_bar_ts", current_bar_ts)
                init_sl = float(meta.get("initial_sl_price") or default_init_sl)
                last_synced_sl = meta.get("last_synced_sl")
                peak_pnl_prev = float(meta.get("peak_pnl_usdc") or 0.0)
                peak_net_prev = float(meta.get("peak_net_pnl_usdc") or 0.0)

            tf_sec = max(tf_to_seconds(cfg.base_tf), 60)
            bars_elapsed = elapsed_bars_between(entry_bar_ts, current_bar_ts, tf_sec)
            min_hold_ok = bars_elapsed >= max(int(cfg.min_hold_bars or 0), 0)

            analysis["status"] = f"Position {side.upper()} ({bars_elapsed}/{cfg.max_hold_bars}b)"
            analysis["setup"] = f"Entrée {entry}$ | Brut {real_pnl_usdc:+.4f}$ | Frais≈{est_fees_usdc:.4f}$ | Net≈{projected_net_pnl_usdc:+.4f}$"

            # Position OCO ouverture US : sorties uniquement SL/TP exchange
            # et sortie horaire 11:30 NY (cycle OCO). Aucune sortie legacy
            # (trailing/stagnation/temps max) ne s'applique.
            if str(meta.get("source") or "") == "us_open_oco":
                icon_side = "🟢 LONG" if side == "long" else "🔻 SHORT"
                line = (
                    f"{icon_side} {symbol} [OCO-US] | Entrée: {entry}$ | Actuel: {live_price}$ | "
                    f"Net≈{projected_net_pnl_usdc:+.4f}$ | SL {float(meta.get('initial_sl_price') or 0.0):.2f}$ "
                    f"TP {float(meta.get('tp_price') or 0.0):.2f}$ | sortie 11:30 NY"
                )
                analysis["status"] = f"Position {side.upper()} OCO-US"
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

            # Position copiée : le trader décide de la sortie (sortie synchronisée
            # dans le cycle copy). Ici, seul le stop de sécurité au risque du
            # trade s'applique ; pas de trailing/stagnation/temps max autonomes.
            with state_lock:
                is_copy_pos = symbol in copy_opened_symbols or str(meta.get("source") or "") == "copy"
                copy_risk_usdc = float(meta.get("copy_risk_usdc") or 0.0)
            effective_max_loss = copy_risk_usdc if (is_copy_pos and copy_risk_usdc > 0) else MAX_LOSS_PER_TRADE_USDC

            if effective_max_loss > 0 and real_pnl_usdc <= -abs(effective_max_loss):
                line = close_position(
                    symbol,
                    pos,
                    f"Stop Loss -{abs(effective_max_loss):.2f} USDC",
                    live_price,
                    pnl_pct,
                    real_pnl_usdc,
                    current_bar_ts,
                    balance_hint=free_usdc,
                )
                analysis["status"] = f"Clôturée (SL -{abs(effective_max_loss):.2f}$)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            fees_covered_and_positive = (
                real_pnl_usdc >= (est_fees_usdc + max(0.0, TRAILING_EXTRA_OVER_FEES_USDC))
                and projected_net_pnl_usdc >= min_trail_activation_net
            )
            callback_usdc = max(0.005, float(TRAILING_CALLBACK_USDC))
            trail_dist_px = max(float(cfg.trailing_dist_mult or DEFAULT_TRAILING_DIST_MULT), 0.15) * atr

            with state_lock:
                new_peak_pnl = max(peak_pnl_prev, real_pnl_usdc)
                new_peak_net = max(peak_net_prev, projected_net_pnl_usdc)
                meta["peak_pnl_usdc"] = new_peak_pnl
                meta["peak_net_pnl_usdc"] = new_peak_net
                if side == "long":
                    peak_px = max(float(meta.get("peak_price", entry)), live_price)
                    meta["peak_price"] = peak_px
                else:
                    trough_px = min(float(meta.get("trough_price", entry)), live_price)
                    meta["trough_price"] = trough_px

                if fees_covered_and_positive:
                    trailing_active = True
                    meta["trailing_active"] = True
                else:
                    trailing_active = bool(meta.get("trailing_active", False))

            # --- Stratégie v2 : gestion « laisser courir » des positions pro ---
            # Breakeven à +1R, trailing 0,5R à partir de +1,5R, plafond 4R.
            # Les sorties legacy (trailing net fixe, stagnation, temps max,
            # objectif ATR) ne s'appliquent pas aux positions pro.
            with state_lock:
                is_pro_pos = str(meta.get("source") or "") == "pro"
                pro_risk_usdc = float(meta.get("pro_risk_usdc") or 0.0)
                pro_sl_pct = float(meta.get("pro_sl_pct") or 0.0)
                pro_tp_pct = float(meta.get("pro_tp_pct") or 0.0)
                pro_tp_stored = float(meta.get("tp_price") or 0.0)
            if is_pro_pos and pro_risk_usdc > 0 and pro_sl_pct > 0:
                peak_price = peak_px if side == "long" else trough_px
                r_now = compute_r_multiple(projected_net_pnl_usdc, pro_risk_usdc)
                with state_lock:
                    pro_peak_r = max(float(meta.get("pro_peak_r") or 0.0), r_now)
                    meta["pro_peak_r"] = pro_peak_r
                # Objectif pro = plafond 4R posé à l'entrée (tp_price mémorisé),
                # jamais l'objectif legacy ATR (tp_dist_ratio) : régression du
                # 2026-12-17, premier trade pro fermé à ~0,42 % par le TP legacy.
                tp_price_pro = pro_tp_stored if pro_tp_stored > 0 else pro_tp_price(
                    side, entry, pro_sl_pct, pro_tp_pct or None
                )
                new_sl = trailing_sl_price(side, entry, peak_price, pro_sl_pct, pro_peak_r)
                current_sl = float(last_synced_sl) if last_synced_sl else init_sl
                improves = (new_sl > current_sl) if side == "long" else (new_sl < current_sl)
                if improves and pro_peak_r >= 1.0:
                    if sync_trailing_sl_on_exchange(symbol, side, float(pos["contracts"]), new_sl, tp_price_pro, spot_mode):
                        with state_lock:
                            meta["last_synced_sl"] = new_sl
                        save_daily_state()
                        current_sl = new_sl
                reason = exit_reason_for(pro_peak_r, r_now)
                tp_hit_pro = (live_price >= tp_price_pro) if side == "long" else (live_price <= tp_price_pro)
                trail_hit = pro_peak_r >= 1.0 and (
                    (live_price <= current_sl) if side == "long" else (live_price >= current_sl)
                )
                if tp_hit_pro or trail_hit:
                    label = "TP" if tp_hit_pro else reason
                    line = close_position(
                        symbol,
                        pos,
                        f"Sortie {label} pro (pic {pro_peak_r:.2f}R, net≈{projected_net_pnl_usdc:+.2f}$)",
                        live_price,
                        pnl_pct,
                        real_pnl_usdc,
                        current_bar_ts,
                        balance_hint=free_usdc,
                    )
                    analysis["status"] = f"Clôturée ({label} pro)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis
                icon_side = "🟢 LONG" if side == "long" else "🔻 SHORT"
                phase = "SL initial" if pro_peak_r < 1.0 else ("Breakeven" if pro_peak_r < 1.5 else "Trailing 0,5R")
                line = (
                    f"{icon_side} {symbol} [PRO] | Entrée: {entry}$ | Actuel: {live_price}$ | "
                    f"Net≈{projected_net_pnl_usdc:+.4f}$ ({r_now:+.2f}R, pic {pro_peak_r:.2f}R) | {phase} SL {current_sl:.2f}$"
                )
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

            sl_price = init_sl
            tp_price = entry * (1.0 + tp_dist_ratio) if side == "long" else entry * (1.0 - tp_dist_ratio)
            if real_pnl_usdc <= 0:
                sl_label = "Attente positif (SL initial)"
            elif not trailing_active:
                sl_label = f"Attente seuil net +{min_trail_activation_net:.2f}$ (reste +{max(0.0, min_trail_activation_net - projected_net_pnl_usdc):.3f}$)"
            else:
                sl_label = "Trail Net ACTIF"

            if trailing_active and not is_copy_pos:
                locked_net_target = max(min_net_exit_req, new_peak_net - callback_usdc)
                usdc_trail_px = compute_usdc_trailing_sl_price(side, entry, contracts, locked_net_target + est_fees_usdc)
                pullback_from_peak_net = (new_peak_net - projected_net_pnl_usdc) >= callback_usdc

                if side == "long":
                    atr_trail_px = peak_px - trail_dist_px
                    new_trail = max(atr_trail_px, usdc_trail_px)
                    breakeven_px = compute_usdc_trailing_sl_price("long", entry, contracts, est_fees_usdc + min_net_exit_req)
                    new_trail = max(new_trail, breakeven_px)
                    reversal_hit = (live_price <= new_trail) or pullback_from_peak_net
                    if new_trail > sl_price:
                        sl_price = new_trail
                        sl_label = f"Trail Net ACTIF (+{locked_net_target:.2f}$)"
                        if last_synced_sl is None or sl_price > float(last_synced_sl) * 1.0015:
                            if sync_trailing_sl_on_exchange(symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode):
                                with state_lock:
                                    meta["last_synced_sl"] = sl_price
                                save_daily_state()
                else:
                    atr_trail_px = trough_px + trail_dist_px
                    new_trail = min(atr_trail_px, usdc_trail_px)
                    breakeven_px = compute_usdc_trailing_sl_price("short", entry, contracts, est_fees_usdc + min_net_exit_req)
                    new_trail = min(new_trail, breakeven_px)
                    reversal_hit = (live_price >= new_trail) or pullback_from_peak_net
                    if new_trail < sl_price:
                        sl_price = new_trail
                        sl_label = f"Trail Net ACTIF (+{locked_net_target:.2f}$)"
                        if last_synced_sl is None or sl_price < float(last_synced_sl) * 0.9985:
                            if sync_trailing_sl_on_exchange(symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode):
                                with state_lock:
                                    meta["last_synced_sl"] = sl_price
                                save_daily_state()

                if reversal_hit and projected_net_pnl_usdc >= min_net_exit_req:
                    line = close_position(
                        symbol,
                        pos,
                        f"Replis Trailing Net (pic +{new_peak_net:.2f}$ -> net≈{projected_net_pnl_usdc:+.2f}$)",
                        live_price,
                        pnl_pct,
                        real_pnl_usdc,
                        current_bar_ts,
                        balance_hint=free_usdc,
                    )
                    analysis["status"] = "Clôturée (Replis Net)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            tp_hit = (live_price >= tp_price) if side == "long" else (live_price <= tp_price)
            if not is_copy_pos and tp_hit and projected_net_pnl_usdc >= min_net_exit_req:
                line = close_position(symbol, pos, "Take-Profit Net", live_price, pnl_pct, real_pnl_usdc, current_bar_ts, balance_hint=free_usdc)
                analysis["status"] = "Clôturée (TP Net)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            sl_hit = (live_price <= sl_price) if side == "long" else (live_price >= sl_price)
            if min_hold_ok and sl_hit:
                line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc, current_bar_ts, balance_hint=free_usdc)
                analysis["status"] = f"Clôturée ({sl_label})"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            move_ratio = abs(live_price - entry) / entry if entry > 0 else 0.0
            if not is_copy_pos and bars_elapsed >= STAGNATION_MAX_BARS and move_ratio < MIN_MOVE_RATIO_FOR_STAGNATION:
                line = close_position(
                    symbol,
                    pos,
                    f"Stagnation ({bars_elapsed}b, mvt {move_ratio * 100:.2f}%)",
                    live_price,
                    pnl_pct,
                    real_pnl_usdc,
                    current_bar_ts,
                    balance_hint=free_usdc,
                )
                analysis["status"] = "Clôturée (Stagnation)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            if not is_copy_pos and bars_elapsed >= cfg.max_hold_bars:
                line = close_position(
                    symbol,
                    pos,
                    f"Temps max atteint ({cfg.max_hold_bars}b)",
                    live_price,
                    pnl_pct,
                    real_pnl_usdc,
                    current_bar_ts,
                    balance_hint=free_usdc,
                )
                analysis["status"] = "Clôturée (Temps max)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            icon_side = "🟢 LONG" if side == "long" else "🔻 SHORT"
            line = (
                f"{icon_side} {symbol} | Entrée: {entry}$ | Actuel: {live_price}$ | "
                f"Brut: {real_pnl_usdc:+.4f}$ | Frais≈{est_fees_usdc:.4f}$ | Net≈{projected_net_pnl_usdc:+.4f}$ | {sl_label}"
            )
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if total_open_positions >= 1:
            line = "⏸️ 1 seul trade à la fois : position déjà ouverte ailleurs"
            analysis["status"] = "1 trade actif"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if copy_enabled_now or PRO_SCALPING_ENABLED:
            # Entrées autonomes legacy désactivées : le copy et le scalping
            # pro (cycle dédié) sont les seules sources d'entrées.
            line = f"👁️ Copy + scalping pro actifs : entrées gérées par les cycles dédiés sur {symbol}"
            analysis["status"] = "Copy/Pro actifs"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if daily_stop_active:
            line = f"🛑 Stop journalier actif sur {symbol}"
            analysis["status"] = "Stop journalier"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        with state_lock:
            last_close_sec = float(last_close_epoch_sec.get(symbol) or 0.0)
            last_ts = last_trade_bar_ts.get(symbol)

        if not IMMEDIATE_REENTRY_ON_CLOSE and COOLDOWN_SECONDS_AFTER_CLOSE > 0 and last_close_sec > 0.0:
            sec_since_close = time.time() - last_close_sec
            if sec_since_close < COOLDOWN_SECONDS_AFTER_CLOSE:
                rem_sec = int(COOLDOWN_SECONDS_AFTER_CLOSE - sec_since_close)
                line = f"⏳ Cooldown post-clôture ({rem_sec}s restantes) sur {symbol}"
                analysis["status"] = "Cooldown"
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if not IMMEDIATE_REENTRY_ON_CLOSE and cfg.cooldown_bars > 0 and last_ts is not None:
            tf_sec = max(tf_to_seconds(cfg.base_tf), 60)
            bars_since_close = elapsed_bars_between(last_ts, current_bar_ts, tf_sec)
            if bars_since_close < cfg.cooldown_bars:
                line = f"⏳ Cooldown ({bars_since_close}/{cfg.cooldown_bars}b) sur {symbol}"
                analysis["status"] = "Cooldown"
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        with state_lock:
            prev_side = last_closed_side.get(symbol)

        if bool(closed["LONG_SETUP"]):
            chosen_side = "long"
        elif (not spot_mode) and bool(closed["SHORT_SETUP"]):
            chosen_side = "short"
        elif ALWAYS_TRADE_ON_CLOSE:
            if spot_mode:
                chosen_side = "long"
            elif prev_side == "long":
                chosen_side = "short"
            elif prev_side == "short":
                chosen_side = "long"
            else:
                chosen_side = "long" if forming_close >= closed_price else "short"
        else:
            chosen_side = None

        if not chosen_side:
            line = f"⚪ En attente d'un signal filtré ({cfg.base_tf}) sur {symbol}"
            analysis["status"] = "En attente"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        amount, required_margin, size_err = calculate_position_notional_and_size(
            symbol=symbol,
            live_price=live_price,
            free_usdc=free_usdc,
            cfg=cfg,
            spot_mode=spot_mode,
        )
        if amount <= 0:
            line = f"⚠️ Taille/marge non valide pour {symbol} ({size_err})"
            analysis["status"] = "Taille/marge invalide"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        eq_cap_ref = equity_ref if (equity_ref and equity_ref > 0) else (free_usdc + used_margin_usdc)
        max_margin_budget = eq_cap_ref * (MAX_MARGIN_USAGE_PCT / 100.0) if eq_cap_ref > 0 else free_usdc
        if (used_margin_usdc + required_margin) > max_margin_budget and max_margin_budget > 0:
            line = f"🛡️ Plafond marge ({MAX_MARGIN_USAGE_PCT:.0f}%) atteint sur {symbol}"
            analysis["status"] = "Plafond marge"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        ok_open, msg_open, free_usdc, total_open_positions, used_margin_usdc = open_position_with_side(
            symbol=symbol,
            chosen_side=chosen_side,
            amount=amount,
            required_margin=required_margin,
            live_price=live_price,
            eff_leverage=eff_leverage,
            spot_mode=spot_mode,
            sl_dist_ratio=sl_dist_ratio,
            tp_dist_ratio=tp_dist_ratio,
            current_bar_ts=current_bar_ts,
            free_usdc=free_usdc,
            used_margin_usdc=used_margin_usdc,
            total_open_positions=total_open_positions,
            is_copy_trade=False,
        )
        if not ok_open:
            analysis["status"] = "Entrée non remplie"
            analysis["detail"] = msg_open
            log_event(msg_open, is_trade=False)
            return msg_open, free_usdc, total_open_positions, used_margin_usdc, analysis

        dir_up = "LONG" if chosen_side == "long" else "SHORT"
        analysis["status"] = f"Trade {dir_up} ouvert"
        analysis["setup"] = f"{dir_up} @ {live_price}$"
        analysis["detail"] = msg_open
        return msg_open, free_usdc, total_open_positions, used_margin_usdc, analysis

    except Exception as e:
        line = f"❌ Erreur sur {symbol}: {e}"
        analysis["detail"] = line
        print(line, flush=True)
        log_event(line, is_trade=False)
        if is_429_error(e):
            time.sleep(8.0)
        return line, free_usdc, total_open_positions, used_margin_usdc, analysis


def bot_loop():
    global daily_trades, daily_losses, consecutive_losses, daily_realized_pnl_usdc, daily_start_equity
    global current_day, last_scan_utc, scan_phase, last_free_usdc, consecutive_network_errors
    global bot_loop_last_heartbeat_ts, bot_loop_last_error, bot_loop_consecutive_errors

    mode_label = "DRY_RUN" if DRY_RUN else ("TESTNET" if USE_TESTNET else "LIVE")
    with state_lock:
        scan_phase = "Résolution symboles & leviers max..."

    resolved_gold = resolved_btc = None
    try:
        fetch_optional_brain_config()
        resolved_gold = resolve_gold_symbol()
        resolved_btc = resolve_btc_symbol()
    except Exception as e:
        print(f"⚠️ Initialisation différée (réseau/rate limit): {e}", flush=True)

    log_event(
        f"Démarrage ({mode_label}) - OR semaine / BTC week-end | Notionnel {UNIFORM_NOTIONAL}$ | Levier max ({MAX_LEVERAGE}x)",
        is_trade=False,
    )

    try:
        with state_lock:
            initial_symbols = list(cryptos)
        for crypto in initial_symbols:
            cfg = PAIR_CONFIGS.get(crypto)
            set_initial_leverage(crypto, get_max_leverage_for_symbol(crypto, cfg))
            time.sleep(1.0)

        for sym_res in (resolved_gold, resolved_btc):
            if sym_res and sym_res not in initial_symbols:
                cfg_r = PAIR_CONFIGS.get(sym_res)
                set_initial_leverage(sym_res, get_max_leverage_for_symbol(sym_res, cfg_r))
                time.sleep(1.0)

        _, initial_eq = get_free_and_total_usdc()
        with state_lock:
            if daily_start_equity is None and initial_eq and initial_eq > 0:
                daily_start_equity = initial_eq
    except Exception as e:
        err_init = f"⚠️ Erreur initialisation bot_loop : {e}"
        print(err_init, flush=True)
        log_event(err_init, is_trade=False)

    while True:
        bot_loop_last_heartbeat_ts = time.time()
        try:
            maybe_keepalive_ping()
            now_utc = pd.Timestamp.now("UTC")
            now_str = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
            with state_lock:
                last_scan_utc = now_str
                scan_phase = "Scan en cours..."

            today = now_utc.date()
            with state_lock:
                if today != current_day:
                    current_day = today
                    daily_trades = 0
                    daily_losses = 0
                    consecutive_losses = 0
                    daily_realized_pnl_usdc = 0.0
                    daily_start_equity = None

            free_usdc, total_eq = get_free_and_total_usdc()

            if total_eq is None:
                consecutive_network_errors += 1
                log_event(
                    f"⚠️ Échec fetch solde ({consecutive_network_errors}/{MAX_CONSECUTIVE_ERRORS})",
                    is_trade=False,
                )
                if consecutive_network_errors >= MAX_CONSECUTIVE_ERRORS:
                    msg = f"🛑 Circuit breaker : {consecutive_network_errors} échecs réseau consécutifs → pause {ERROR_BACKOFF_SEC}s"
                    log_event(msg, is_trade=False)
                    send_telegram_message(msg)
                    time.sleep(ERROR_BACKOFF_SEC)
                    consecutive_network_errors = 0
                else:
                    time.sleep(LOOP_INTERVAL)
                continue
            else:
                consecutive_network_errors = 0

            with state_lock:
                if daily_start_equity is None and total_eq > 0:
                    daily_start_equity = total_eq

            equity_ref = total_eq if (total_eq and total_eq > 0) else (daily_start_equity or free_usdc)
            time.sleep(0.3)
            refreshed_snapshot = fetch_positions_snapshot()
            # Fail-closed : lecture positions en échec (None) = aucune entrée
            # ce cycle (copy/pro/check_signal sautés). Les protections exchange
            # des positions connues restent en place, rien n'est annulé.
            snapshot_failed = refreshed_snapshot is None
            if not snapshot_failed:
                positions_snapshot = refreshed_snapshot
                total_open_positions = len(positions_snapshot)
            else:
                positions_snapshot = {}
                with state_lock:
                    total_open_positions = max(1, len(active_position_meta))
            used_margin_usdc = estimate_used_margin_usdc(positions_snapshot)
            stop_hit, stop_reason = is_daily_stop_hit()
            if stop_hit and CLOSE_POSITIONS_ON_DAILY_SL and positions_snapshot:
                for sym, p in list(positions_snapshot.items()):
                    cfg_p = PAIR_CONFIGS.get(sym) or next(iter(PAIR_CONFIGS.values()))
                    lev_p = 1 if is_spot_symbol(sym) else get_max_leverage_for_symbol(sym, cfg_p)
                    px_p = get_current_price(sym, p.get("entry_price"), fetch_ticker_allowed=True)
                    pnl_pct_p, pnl_usdc_p = compute_real_pnl_usdc(p, px_p, leverage=lev_p)
                    close_position(sym, {**p, "pnl_pct": pnl_pct_p, "pnl_usdc": pnl_usdc_p}, stop_reason, px_p, pnl_pct_p, pnl_usdc_p, balance_hint=free_usdc)
                refreshed_snapshot = fetch_positions_snapshot()
                if refreshed_snapshot is not None:
                    positions_snapshot = refreshed_snapshot
                    total_open_positions = len(positions_snapshot)
                else:
                    total_open_positions = max(total_open_positions, 1)
                used_margin_usdc = estimate_used_margin_usdc(positions_snapshot)

            if snapshot_failed:
                print("⏸️ Snapshot positions indisponible : copy/pro/entrées suspendus ce cycle (fail-closed)", flush=True)
            # OCO pré-ouverture US : prioritaire sur copy/pro (exclusion
            # mutuelle). Tourne même snapshot en échec pour les annulations
            # de sécurité ; aucune pose/clôture décidée dans ce cas.
            with state_lock:
                scan_phase = "OCO ouverture US..."
            try:
                free_usdc, used_margin_usdc, total_open_positions, positions_snapshot = execute_us_open_oco_cycle(
                    now_utc=now_utc,
                    equity_ref=equity_ref,
                    free_usdc=free_usdc,
                    used_margin_usdc=used_margin_usdc,
                    positions_snapshot=None if snapshot_failed else positions_snapshot,
                    total_open_positions=total_open_positions,
                    daily_stop_active=stop_hit,
                )
                if positions_snapshot is None:
                    positions_snapshot = {}
            except Exception as e:
                print(f"[OCO-US] Cycle en erreur : {e}", flush=True)
                log_event(f"[OCO-US] Cycle en erreur : {e}", is_trade=False)
            with state_lock:
                scan_phase = "Sync Copy-Trading..."
            if not snapshot_failed:
                free_usdc, used_margin_usdc, total_open_positions, positions_snapshot = execute_copy_trading_cycle(
                    now_utc=now_utc,
                    equity_ref=equity_ref,
                    free_usdc=free_usdc,
                    used_margin_usdc=used_margin_usdc,
                    positions_snapshot=positions_snapshot,
                    total_open_positions=total_open_positions,
                    daily_stop_active=stop_hit,
                )

            # Scalping pro autonome : seulement si le copy n'a rien ouvert.
            with state_lock:
                scan_phase = "Scalping pro (4h/1h/15m)..."
            if not snapshot_failed:
                free_usdc, used_margin_usdc, total_open_positions, positions_snapshot = execute_pro_scalping_cycle(
                    now_utc=now_utc,
                    equity_ref=equity_ref,
                    free_usdc=free_usdc,
                    used_margin_usdc=used_margin_usdc,
                    positions_snapshot=positions_snapshot,
                    total_open_positions=total_open_positions,
                    daily_stop_active=stop_hit,
                )

            # Variante momentum en ombre : mesure seule, aucun ordre réel.
            try:
                execute_preopen_bias_shadow_cycle(now_utc)
            except Exception as e:
                print(f"[BIAIS15H-OMBRE] Cycle en erreur (sans impact réel) : {e}", flush=True)
            try:
                execute_shadow_momentum_cycle()
            except Exception as e:
                print(f"[OMBRE] Cycle ombre en erreur (sans impact réel) : {e}", flush=True)

            now_str = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
            with state_lock:
                last_scan_utc = now_str
                last_free_usdc = free_usdc
                losses_now = daily_losses
                trades_now = daily_trades
                pnl_day_now = daily_realized_pnl_usdc
                scan_symbols = list(cryptos)

            win_label = "OR + BTC (tous les jours)" if COPY_BTC_EVERY_DAY else ("WEEK-END (BTC)" if is_weekend_utc(now_utc) else "SEMAINE (OR)")
            print(
                f"\n--- Scan [{mode_label} | {win_label}] | {now_str} | Solde libre: {free_usdc:.2f} USDC | "
                f"Marge: {used_margin_usdc:.2f} USDC | Pos: {total_open_positions}/1 | "
                f"Trades jour: {trades_now} | PnL net jour: {pnl_day_now:+.2f} USDC ---",
                flush=True,
            )

            for crypto in scan_symbols:
                with state_lock:
                    scan_phase = f"Analyse {crypto}..."
                if snapshot_failed:
                    line = f"⏸️ {crypto} : snapshot positions indisponible, entrées suspendues ce cycle (fail-closed)"
                    analysis = {"symbol": crypto, "status": "Snapshot indisponible", "detail": line}
                    print(line, flush=True)
                    with state_lock:
                        last_scan_utc = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
                        last_pair_lines[crypto] = line
                        last_pair_analysis[crypto] = analysis
                        last_free_usdc = free_usdc
                    continue
                line, free_usdc, total_open_positions, used_margin_usdc, analysis = check_signal(
                    crypto,
                    free_usdc=free_usdc,
                    equity_ref=equity_ref,
                    daily_stop_active=stop_hit,
                    total_open_positions=total_open_positions,
                    positions_snapshot=positions_snapshot,
                    used_margin_usdc=used_margin_usdc,
                )
                print(line, flush=True)
                with state_lock:
                    last_scan_utc = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
                    last_pair_lines[crypto] = line
                    last_pair_analysis[crypto] = analysis
                    last_free_usdc = free_usdc
                time.sleep(PAIR_SLEEP_SECONDS)

            with state_lock:
                scan_time_done = last_scan_utc or now_str
                trades_done = daily_trades
                pnl_done = daily_realized_pnl_usdc
                losses_done = daily_losses
                scan_pairs_payload = []
                for sym in scan_symbols:
                    item = dict(last_pair_analysis.get(sym) or {"symbol": sym})
                    item["line"] = last_pair_lines.get(sym, "")
                    scan_pairs_payload.append(item)

            envoyer_scan_au_cerveau(
                now_str=scan_time_done,
                free_usdc=free_usdc,
                used_margin_usdc=used_margin_usdc,
                total_open_positions=total_open_positions,
                trades_now=trades_now,
                pnl_day_now=pnl_done,
                losses_now=losses_done,
                pair_results=scan_pairs_payload,
            )

            save_daily_state()

            with state_lock:
                scan_phase = f"Pause {LOOP_INTERVAL}s..."
            time.sleep(LOOP_INTERVAL)
            bot_loop_consecutive_errors = 0
            bot_loop_last_error = ""
        except Exception as e:
            bot_loop_consecutive_errors += 1
            bot_loop_last_error = f"{type(e).__name__}: {e}"
            delay = loop_error_backoff_seconds(e, bot_loop_consecutive_errors)
            msg = f"⚠️ Cycle bot en erreur ({bot_loop_consecutive_errors}) : {bot_loop_last_error} → reprise dans {delay:.0f}s"
            print(msg, flush=True)
            try:
                log_event(msg, is_trade=False)
            except Exception:
                pass
            bot_loop_last_heartbeat_ts = time.time()
            time.sleep(delay)


def start_bot_thread_once():
    global bot_thread_started, bot_thread
    if not RUN_BOT_LOOP:
        return
    with state_lock:
        if bot_thread_started:
            return
        bot_thread_started = True
    bot_thread = threading.Thread(target=bot_loop, daemon=True)
    bot_thread.start()


def is_authorized():
    # Fail-closed : sans token configuré, aucun accès aux données ni aux API.
    if not DASHBOARD_TOKEN:
        return False
    auth = request.headers.get("Authorization", "")
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if not token:
        token = request.headers.get("X-Dashboard-Token", "")
    if not token:
        return False
    return hmac.compare_digest(token, DASHBOARD_TOKEN)


DASHBOARD_HTML = """
<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no" />
  <title>Hyperliquid Scalper</title>

  <link rel="manifest" href="/manifest.json">
  <meta name="theme-color" content="#0f172a">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Scalper">
  <link rel="apple-touch-icon" href="/icon.svg">
  <link rel="icon" type="image/svg+xml" href="/icon.svg">

  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #f8fafc; margin: 0; padding: 14px; }
    .wrap { max-width: 880px; margin: 0 auto; }
    .top { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
    h1 { font-size: 1.2rem; margin: 0; }
    .live-badge { display: inline-flex; align-items: center; gap: 6px; background: #064e3b; color: #34d399; padding: 4px 10px; border-radius: 999px; font-size: 0.8rem; font-weight: bold; }
    .live-badge.warn { background: #78350f; color: #fbbf24; }
    .live-dot { width: 8px; height: 8px; background-color: currentColor; border-radius: 50%; animation: pulse 1.5s infinite; }
    @keyframes pulse { 0% { opacity: 1; } 50% { opacity: 0.4; } 100% { opacity: 1; } }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 14px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 12px; }
    .label { font-size: 0.76rem; color: #94a3b8; margin-bottom: 4px; }
    .val { font-size: 1.05rem; font-weight: 700; }
    .panel { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px; margin-bottom: 14px; }
    .panel h2 { font-size: 0.95rem; margin: 0 0 10px; color: #e2e8f0; }
    .pair-card { background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 10px; margin-bottom: 8px; }
    .pair-head { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-weight: 700; margin-bottom: 6px; }
    .badge { font-size: 0.75rem; padding: 2px 8px; border-radius: 999px; background: #334155; color: #e2e8f0; }
    .metrics { display: flex; flex-wrap: wrap; gap: 10px; font-size: 0.82rem; color: #cbd5e1; margin-bottom: 6px; }
    .detail { font-size: 0.84rem; color: #94a3b8; }
    .row { padding: 7px 0; border-bottom: 1px solid #334155; font-size: 0.84rem; word-break: break-word; }
    .row:last-child { border-bottom: 0; }
    .muted { color: #94a3b8; font-size: 0.8rem; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <h1>Hyperliquid Scalper</h1>
        <div class="muted" id="scanTime">Dernier scan : chargement...</div>
        <div class="muted" id="syncInfo">Synchro web : en attente...</div>
      </div>
      <div class="live-badge" id="liveBadge"><div class="live-dot"></div> <span id="liveText">LIVE</span></div>
    </div>

    <div class="grid">
      <div class="card"><div class="label">Solde libre</div><div class="val" id="freeUsdc">-</div></div>
      <div class="card"><div class="label">PnL net jour</div><div class="val" id="pnlDay">-</div></div>
      <div class="card"><div class="label">Pertes jour</div><div class="val" id="losses">-</div></div>
      <div class="card"><div class="label">Notionnel cible</div><div class="val" id="notionalVal">-</div></div>
    </div>

    <div class="panel">
      <h2>Copy-Trading On-Chain</h2>
      <div id="copyStatus" class="detail">Chargement du moteur copy-trading...</div>
    </div>

    <div class="panel">
      <h2>Trades pris / clôturés (historique récent)</h2>
      <div id="tradesList">Chargement...</div>
    </div>

    <div class="panel">
      <h2>Analyse technique par paire</h2>
      <div id="pairsAnalysis">Chargement...</div>
    </div>

    <div class="panel">
      <h2>Journal complet des événements</h2>
      <div id="eventsList">Chargement...</div>
    </div>
  </div>

  <script>
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' }).then((reg) => {
        reg.update().catch(() => {});
      }).catch(() => {});
    }

    function getToken() {
      const params = new URLSearchParams(window.location.search);
      const fromUrl = params.get('token');
      if (fromUrl) {
        // Migration douce : on range le token puis on le retire de l'URL visible.
        sessionStorage.setItem('dashboard_token', fromUrl);
        params.delete('token');
        const rest = params.toString();
        window.history.replaceState({}, '', window.location.pathname + (rest ? `?${rest}` : ''));
        return fromUrl;
      }
      let t = sessionStorage.getItem('dashboard_token') || '';
      if (!t) {
        t = window.prompt('Token du dashboard :') || '';
        if (t) sessionStorage.setItem('dashboard_token', t);
      }
      return t;
    }
    let token = getToken();

    function escapeHtml(str) {
      return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function fmt(v, suffix = '') {
      return (v === null || v === undefined) ? '-' : `${escapeHtml(v)}${escapeHtml(suffix)}`;
    }

    function setSyncState(ok, text) {
      const badge = document.getElementById('liveBadge');
      const liveText = document.getElementById('liveText');
      const syncInfo = document.getElementById('syncInfo');
      if (ok) {
        badge.classList.remove('warn');
        liveText.textContent = 'LIVE';
      } else {
        badge.classList.add('warn');
        liveText.textContent = 'ALERTE';
      }
      syncInfo.textContent = text;
    }

    async function loadStatus() {
      try {
        const res = await fetch(`/status?_t=${Date.now()}`, {
          cache: 'no-store',
          headers: { 'X-Dashboard-Token': token }
        });
        if (res.status === 401) {
          sessionStorage.removeItem('dashboard_token');
          token = '';
          setSyncState(false, 'Token refusé : recharge la page pour le ressaisir');
          return;
        }
        if (!res.ok) {
          setSyncState(false, `Erreur HTTP ${res.status} sur /status`);
          return;
        }
        const d = await res.json();
        const nowLocal = new Date().toLocaleTimeString('fr-FR');
        setSyncState(true, `Synchro web OK à ${nowLocal} | Phase : ${d.scan_phase || 'Actif'}`);

        document.getElementById('scanTime').textContent = `Dernier scan : ${d.last_scan_utc || 'en attente'} | Trades jour : ${d.daily_trades} | Max pos : 1 | Levier max : ${d.leverage}x`;
        document.getElementById('freeUsdc').textContent = `${Number(d.free_usdc || 0).toFixed(2)} USDC`;

        const pnl = Number(d.daily_realized_pnl_usdc || 0);
        document.getElementById('pnlDay').textContent = `${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} USDC`;
        document.getElementById('losses').textContent = `${d.daily_losses}`;
        document.getElementById('notionalVal').textContent = `${Number(d.active_notional || 0).toFixed(0)} USDC`;

        const ct = d.copy_trading || {};
        const tInfo = ct.target || {};
        const cs = ct.settings || {};
        const addrTxt = tInfo.address ? `${tInfo.address.slice(0, 8)}...${tInfo.address.slice(-6)}` : 'Aucun';
        document.getElementById('copyStatus').innerHTML = `
          <div class="pair-card">
            <div class="pair-head">
              <span>Mode: ${ct.enabled ? 'ACTIVÉ' : 'DÉSACTIVÉ'}${ct.dry_run ? ' · SIMULATION' : ''}</span>
              <span class="badge">${escapeHtml(ct.status || '-')}</span>
            </div>
            <div class="metrics">
              <span>Wallet suivi: <b>${escapeHtml(addrTxt)}</b></span>
              <span>Capital trader: <b>${fmt(tInfo.account_value, '$')}</b></span>
              <span>Gain 30j: <b>${fmt(tInfo.pnl_month, '$')}</b></span>
              <span>WinRate: <b>${fmt(tInfo.win_rate_pct, '%')}</b></span>
              <span>Trades/j: <b>${fmt(tInfo.trades_per_day)}</b></span>
              <span>Levier cible: <b>${fmt(tInfo.current_leverage, 'x')}</b></span>
            </div>
            <div class="metrics">
              <span>Risque/trade: <b>${fmt(cs.risk_pct_per_trade, '%')}</b></span>
              <span>Stop: <b>${fmt(cs.sl_pct, '%')}</b></span>
              <span>Levier max copy: <b>${fmt(cs.max_leverage, 'x')}</b></span>
              <span>Écart entrée max: <b>${fmt(cs.max_entry_deviation_pct, '%')}</b></span>
              ${ct.dry_run ? `<span>Capital simulé: <b>${fmt(ct.dry_balance_usdc, ' USDC')}</b></span>` : ''}
            </div>
          </div>
        `;

        const trades = d.recent_trades || [];
        document.getElementById('tradesList').innerHTML = trades.length
          ? trades.map(t => `<div class="row">${escapeHtml(t)}</div>`).join('')
          : '<div class="row muted">Aucun trade pris ou clôturé pour le moment.</div>';

        const analysisMap = d.pairs_analysis || {};
        const pairsHtml = Object.values(analysisMap).map(a => `
          <div class="pair-card">
            <div class="pair-head">
              <span>${escapeHtml(a.symbol)} — ${fmt(a.price, '$')}</span>
              <span class="badge">${fmt(a.status)}</span>
            </div>
            <div class="metrics">
              <span>RSI7: <b>${fmt(a.rsi)}</b></span>
              <span>ADX: <b>${fmt(a.adx)}</b></span>
              <span>Vol: <b>${fmt(a.vol_ratio, 'x')}</b></span>
              <span>ATR: <b>${fmt(a.atr_pct, '%')}</b></span>
              <span>EMA9/21: <b>${fmt(a.ema9)} / ${fmt(a.ema21)}</b></span>
              <span>Setup: <b>${fmt(a.setup)}</b></span>
            </div>
            <div class="detail">${fmt(a.detail)}</div>
          </div>
        `).join('');
        document.getElementById('pairsAnalysis').innerHTML = pairsHtml || '<div class="row">Aucune donnée</div>';

        const events = d.recent_events || [];
        document.getElementById('eventsList').innerHTML = events.length
          ? events.map(ev => `<div class="row">${escapeHtml(ev)}</div>`).join('')
          : '<div class="row muted">Aucun événement enregistré.</div>';
      } catch (e) {
        setSyncState(false, `Erreur réseau /status : ${e.message || e}`);
      }
    }

    loadStatus();
    setInterval(loadStatus, 2000);
  </script>
</body>
</html>
"""


@app.route("/")
def home():
    start_bot_thread_once()
    # La page elle-même ne contient aucune donnée : /status et les API exigent le token en en-tête.
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/dashboard")
def dashboard():
    start_bot_thread_once()
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/api/copy/target", methods=["POST"])
def api_set_copy_target():
    global copy_active_target, COPY_OVERRIDE_TARGET, COPY_TRADING_ENABLED
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    t_obj = body.get("target_trader") if isinstance(body.get("target_trader"), dict) else body
    addr = str((t_obj or {}).get("address") or "").strip()
    if not addr:
        return jsonify({"error": "address required"}), 400
    with state_lock:
        COPY_OVERRIDE_TARGET = addr
        copy_active_target = t_obj
        if "enabled" in body:
            COPY_TRADING_ENABLED = bool(body["enabled"])
    save_daily_state()
    return jsonify({"status": "ok", "target": copy_active_target, "enabled": COPY_TRADING_ENABLED}), 200


@app.route("/api/copy/sync", methods=["POST"])
def api_sync_copy_scanner():
    global copy_active_target
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "invalid payload"}), 400

    try:
        tmp_path = BEST_TRADER_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, BEST_TRADER_FILE)
    except Exception as e:
        print(f"⚠️ Impossible d'écrire {BEST_TRADER_FILE} via /api/copy/sync: {e}", flush=True)

    asset_mode = get_active_copy_asset_mode()
    if asset_mode == "ALL":
        chosen = body.get("best_btc") or body.get("best_gold")
    else:
        chosen = body.get("best_gold") if asset_mode == "GOLD_ONLY" else body.get("best_btc")
    chosen = chosen or body.get("best_trader")
    if isinstance(chosen, dict) and chosen.get("address"):
        with state_lock:
            copy_active_target = chosen
        save_daily_state()

    return jsonify({"status": "ok", "asset_mode": asset_mode, "target": copy_active_target}), 200


@app.route("/api/copy/toggle", methods=["POST"])
def api_toggle_copy():
    global COPY_TRADING_ENABLED
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    with state_lock:
        if "enabled" in body:
            COPY_TRADING_ENABLED = bool(body["enabled"])
        else:
            COPY_TRADING_ENABLED = not COPY_TRADING_ENABLED
        enabled_now = COPY_TRADING_ENABLED
    save_daily_state()
    return jsonify({"status": "ok", "copy_trading_enabled": enabled_now}), 200


@app.route("/status")
def status():
    start_bot_thread_once()
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    stop_hit, stop_reason = is_daily_stop_hit()
    active_notional_val = round(get_active_window_notional(), 2)
    with state_lock:
        asset_m = copy_active_asset_mode
        active_t = copy_active_target or load_target_trader_for_asset(asset_m)
        payload = {
            "pairs": list(cryptos),
            "leverage": MAX_LEVERAGE,
            "max_total_positions": 1,
            "uniform_notional": UNIFORM_NOTIONAL,
            "active_notional": active_notional_val,
            "free_usdc": round(last_free_usdc, 2),
            "last_scan_utc": last_scan_utc,
            "scan_phase": scan_phase,
            "daily_trades": daily_trades,
            "max_daily_trades": MAX_DAILY_TRADES,
            "daily_losses": daily_losses,
            "max_daily_losses": MAX_DAILY_LOSSES,
            "daily_realized_pnl_usdc": round(daily_realized_pnl_usdc, 4),
            "daily_start_equity": daily_start_equity,
            "daily_stop_active": stop_hit,
            "daily_stop_reason": stop_reason,
            "brain_last_status": brain_last_status,
            "brain_last_error": brain_last_error,
            "brain_last_ok_utc": brain_last_ok_utc,
            "copy_trading": {
                "enabled": COPY_TRADING_ENABLED,
                "asset_mode": asset_m,
                "status": copy_last_status,
                "target": active_t,
                "targets_count": len(copy_last_targets or {}),
                "dry_run": DRY_RUN,
                "dry_balance_usdc": round(DRY_RUN_BALANCE_USDC + dry_realized_total_usdc, 2) if DRY_RUN else None,
                "settings": {
                    "risk_pct_per_trade": COPY_RISK_PCT_PER_TRADE,
                    "sl_pct": COPY_SL_PCT,
                    "max_leverage": COPY_MAX_LEVERAGE,
                    "max_entry_deviation_pct": COPY_MAX_ENTRY_DEVIATION_PCT,
                    "exit_confirmations": COPY_EXIT_CONFIRMATIONS,
                    "btc_every_day": COPY_BTC_EVERY_DAY,
                },
            },
            "keepalive_pings": dict(_keepalive_last_status),
            "pro_scalping": {
                "enabled": PRO_SCALPING_ENABLED,
                "status": pro_last_status,
                "risk_pct_per_trade": PRO_RISK_PCT_PER_TRADE,
                "max_leverage": PRO_MAX_LEVERAGE,
                "timeframes": "4h biais / 1h structure / 15m déclencheur",
            },
            "us_open_oco": {
                "enabled": US_OPEN_OCO_ENABLED,
                "status": us_open_oco_last_status,
                "state": dict(us_open_oco_state),
                "journal_recent": list(us_open_oco_journal)[-10:],
                "risk_pct_per_trade": us_open_oco.RISK_PCT_PER_TRADE,
                "max_notional_usdc": us_open_oco.MAX_NOTIONAL_USDC,
            },
            "pairs_status": dict(last_pair_lines),
            "pairs_analysis": {k: dict(v) for k, v in last_pair_analysis.items()},
            "recent_trades": list(recent_trades),
            "recent_events": list(recent_events),
        }
    return jsonify(payload), 200, {"Cache-Control": "no-store"}


# --- INITIALISATION AU DÉMARRAGE ---
load_daily_state()
restore_daily_state_from_brain()
start_bot_thread_once()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
