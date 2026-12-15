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
    is_btc_coin,
    is_gold_coin,
    load_target_trader_for_asset,
)

app = Flask(__name__)

# --- CONFIGURATION HYPERLIQUID ---
HL_PRIVATE_KEY = os.environ.get("HYPERLIQUID_PRIVATE_KEY", "").strip()
HL_WALLET_ADDRESS = os.environ.get("HYPERLIQUID_WALLET_ADDRESS", "").strip()
USE_TESTNET = os.environ.get("HYPERLIQUID_TESTNET", "false").lower() == "true"
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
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
    "BRAIN_URL", "https://brainbot-4wcm.onrender.com/api/crypto/webhook"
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

# --- SCALPING CONTINU : PETITS GAINS FRÉQUENTS NETS DE FRAIS ---
LOOP_INTERVAL = int(os.environ.get("LOOP_INTERVAL", "12"))
PAIR_SLEEP_SECONDS = float(os.environ.get("PAIR_SLEEP_SECONDS", "0.6"))
USE_TICKER_ON_OPEN_POS = os.environ.get("USE_TICKER_ON_OPEN_POS", "true").lower() == "true"
MARKET_SLIPPAGE = float(os.environ.get("MARKET_SLIPPAGE", "0.0008"))
PLACE_EXCHANGE_SL_TP = os.environ.get("PLACE_EXCHANGE_SL_TP", "true").lower() == "true"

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
WEEKDAY_TRADES_BTC = os.environ.get("WEEKDAY_TRADES_BTC", "false").lower() == "true"
WEEKEND_TRADES_BTC = os.environ.get("WEEKEND_TRADES_BTC", "true").lower() == "true"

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

MAX_DAILY_TRADES = int(os.environ.get("MAX_DAILY_TRADES", "0"))
MAX_DAILY_LOSSES = int(os.environ.get("MAX_DAILY_LOSSES", "0"))
MAX_CONSECUTIVE_LOSSES = int(os.environ.get("MAX_CONSECUTIVE_LOSSES", "0"))
MAX_DAILY_LOSS_PCT = float(os.environ.get("MAX_DAILY_LOSS_PCT", "0.0"))
CLOSE_POSITIONS_ON_DAILY_SL = os.environ.get("CLOSE_POSITIONS_ON_DAILY_SL", "false").lower() == "true"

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
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    return "BTC_ONLY" if is_weekend_utc(ts) else "GOLD_ONLY"


def is_coin_allowed_for_copy(coin: str, now_utc: pd.Timestamp | None = None) -> bool:
    ts = now_utc if now_utc is not None else pd.Timestamp.now("UTC")
    c = str(coin or "").strip().upper()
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
copy_last_targets: dict = {}
copy_active_asset_mode = get_active_copy_asset_mode()
copy_opened_symbols: set[str] = set()

last_trade_bar_ts = {sym: None for sym in cryptos}
last_close_epoch_sec = {sym: 0.0 for sym in cryptos}
last_closed_side = {sym: None for sym in cryptos}
active_position_meta = {}
dry_run_positions = {}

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


def is_429_error(exc: Exception) -> bool:
    txt = str(exc).lower()
    return "429" in txt or "too many requests" in txt or "rate limit" in txt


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


def save_daily_state():
    try:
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
                }
            state = {
                "current_day": str(current_day),
                "daily_trades": int(daily_trades),
                "daily_losses": int(daily_losses),
                "consecutive_losses": int(consecutive_losses),
                "daily_realized_pnl_usdc": float(daily_realized_pnl_usdc),
                "daily_start_equity": daily_start_equity,
                "copy_trading_enabled": bool(COPY_TRADING_ENABLED),
                "copy_active_target": copy_active_target,
                "copy_opened_symbols": list(copy_opened_symbols),
                "seen_trade_ids": list(seen_trade_ids)[-200:],
                "last_trade_bar_ts": {k: int(v) for k, v in last_trade_bar_ts.items() if v is not None},
                "last_close_epoch_sec": {k: float(v) for k, v in last_close_epoch_sec.items() if float(v or 0.0) > 0.0},
                "last_closed_side": {k: v for k, v in last_closed_side.items() if v in ("long", "short")},
                "active_position_meta": serialized_meta,
            }
        tmp_path = STATE_FILE + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(state, f)
        os.replace(tmp_path, STATE_FILE)
    except Exception as e:
        print(f"⚠️ Impossible de sauvegarder l'état journalier: {e}", flush=True)


def load_daily_state():
    global current_day, daily_trades, daily_losses, consecutive_losses
    global daily_realized_pnl_usdc, daily_start_equity, last_trade_bar_ts
    global last_close_epoch_sec, last_closed_side, active_position_meta, seen_trade_ids
    global COPY_TRADING_ENABLED, copy_active_target, copy_opened_symbols
    try:
        if not os.path.exists(STATE_FILE):
            return
        with open(STATE_FILE, "r") as f:
            state = json.load(f)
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
            if saved_day != today_str:
                active_position_meta = {
                    k: dict(v) for k, v in saved_meta.items() if isinstance(v, dict)
                }
                return
            daily_trades = int(state.get("daily_trades", 0))
            daily_losses = int(state.get("daily_losses", 0))
            consecutive_losses = int(state.get("consecutive_losses", 0))
            daily_realized_pnl_usdc = float(state.get("daily_realized_pnl_usdc", 0.0))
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
    except Exception as e:
        print(f"⚠️ Impossible de charger l'état journalier: {e}", flush=True)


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
    return jsonify({
        "status": "ok",
        "scan_phase": scan_phase,
        "last_scan_utc": last_scan_utc,
        "copy_trading_enabled": COPY_TRADING_ENABLED,
        "copy_active_asset_mode": copy_active_asset_mode,
        "brain_last_status": brain_last_status,
        "brain_last_error": brain_last_error,
    }), 200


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


def get_free_and_total_usdc():
    if DRY_RUN:
        with state_lock:
            used_dry = sum(p.get("margin_used", 0.0) for p in dry_run_positions.values())
        free_dry = max(0.0, 82.93 - used_dry)
        return free_dry, 82.93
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
        total_raw = usdc_info.get("total")
        if total_raw is not None and float(total_raw) > 0:
            total = float(total_raw)
        else:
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


def fetch_real_close_pnl(symbol, fallback_pnl):
    if DRY_RUN or not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        return fallback_pnl, 0.0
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
            return fallback_pnl, 0.0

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
            return net, fee_cost

        return fallback_pnl, 0.0
    except Exception as e:
        print(f"⚠️ Impossible de récupérer closedPnl réel sur {symbol}: {e}", flush=True)
        return fallback_pnl, 0.0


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

            realized_delta = 0.0
            new_trades_found = 0
            for tr in trades or []:
                tid = str(tr.get("id") or tr.get("order") or tr.get("timestamp") or "")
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

                realized_delta += float(closed_pnl_raw) - fee_cost
                new_trades_found += 1

            if new_trades_found > 0:
                with state_lock:
                    last_close_epoch_sec[sym] = max(float(last_close_epoch_sec.get(sym) or 0.0), now_sec)
                    daily_realized_pnl_usdc += realized_delta
                    if realized_delta < 0:
                        daily_losses += 1
                        consecutive_losses += 1
                    elif realized_delta >
