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
BRAIN_TOKEN = (
    os.environ.get("BRAIN_TOKEN", "").strip()
    or os.environ.get("ORCHESTRATOR_SECRET", "").strip()
    or os.environ.get("API_SECRET", "").strip()
)

# --- PARAMÈTRES GLOBAUX D'EXÉCUTION ---
LOOP_INTERVAL = int(os.environ.get("LOOP_INTERVAL", "30"))
PAIR_SLEEP_SECONDS = float(os.environ.get("PAIR_SLEEP_SECONDS", "2.0"))
USE_TICKER_ON_OPEN_POS = os.environ.get("USE_TICKER_ON_OPEN_POS", "true").lower() == "true"
MARKET_SLIPPAGE = float(os.environ.get("MARKET_SLIPPAGE", "0.0005"))
PLACE_EXCHANGE_SL_TP = os.environ.get("PLACE_EXCHANGE_SL_TP", "true").lower() == "true"
LEVERAGE = int(os.environ.get("LEVERAGE", "5"))
UNIFORM_NOTIONAL = float(os.environ.get("UNIFORM_NOTIONAL", "50.0"))
MAX_POSITIONS_PER_SYMBOL = 1
MAX_TOTAL_POSITIONS = int(os.environ.get("MAX_TOTAL_POSITIONS", "1"))
MAX_MARGIN_USAGE_PCT = float(os.environ.get("MAX_MARGIN_USAGE_PCT", "75.0"))

# Activation optionnelle de GOLD / PAXG (HIP-3 / perp)
ENABLE_GOLD = os.environ.get("ENABLE_GOLD", "true").lower() == "true"
GOLD_NOTIONAL = float(os.environ.get("GOLD_NOTIONAL", str(UNIFORM_NOTIONAL)))
GOLD_MIN_ATR_PCT = float(os.environ.get("GOLD_MIN_ATR_PCT", "0.0008"))

# --- GESTION DU TRADE EN USDC (SL FIXE & TRAILING STOP) ---
MAX_LOSS_PER_TRADE_USDC = float(os.environ.get("MAX_LOSS_PER_TRADE_USDC", "0.0"))
TRAILING_ACTIVATE_USDC = float(os.environ.get("TRAILING_ACTIVATE_USDC", "0.0"))
TRAILING_CALLBACK_USDC = float(os.environ.get("TRAILING_CALLBACK_USDC", "0.0"))
MIN_HOLD_SECONDS = int(os.environ.get("MIN_HOLD_SECONDS", "180"))
MIN_NET_PROFIT_EXIT_USDC = float(os.environ.get("MIN_NET_PROFIT_EXIT_USDC", "0.05"))
TRAILING_SYNC_MIN_DELTA_PCT = float(os.environ.get("TRAILING_SYNC_MIN_DELTA_PCT", "0.0015"))

# === Entrées maker / exécution ===
USE_MAKER_ENTRY = os.environ.get("USE_MAKER_ENTRY", "true").lower() == "true"
MAKER_ENTRY_TIMEOUT_SEC = float(os.environ.get("MAKER_ENTRY_TIMEOUT_SEC", "15.0"))
MAKER_ENTRY_OFFSET_PCT = float(os.environ.get("MAKER_ENTRY_OFFSET_PCT", "0.0001"))
MAKER_FALLBACK_MARKET = os.environ.get("MAKER_FALLBACK_MARKET", "false").lower() == "true"

# === Journal CSV des trades ===
TRADES_LOG_FILE = os.environ.get("TRADES_LOG_FILE", "trades_log.csv")

# === Circuit breaker réseau ===
MAX_CONSECUTIVE_ERRORS = int(os.environ.get("MAX_CONSECUTIVE_ERRORS", "5"))
ERROR_BACKOFF_SEC = int(os.environ.get("ERROR_BACKOFF_SEC", "300"))

# Ajustements stratégie quotidienne sélective (anti-bruit, frais & tenue)
SCALP_BASE_TF = os.environ.get("SCALP_BASE_TF", "5m").strip() or "5m"
SCALP_HTF_TF = os.environ.get("SCALP_HTF_TF", "1h").strip() or "1h"
VOL_MULT_SCALE = float(os.environ.get("VOL_MULT_SCALE", "1.0"))
COOLDOWN_REDUCTION = int(os.environ.get("COOLDOWN_REDUCTION", "0"))
TRAILING_ACTIVATE_MULT_OVERRIDE = os.environ.get("TRAILING_ACTIVATE_MULT", "").strip()
TRAILING_DIST_MULT_OVERRIDE = os.environ.get("TRAILING_DIST_MULT", "").strip()
REQUIRE_EMA_SLOPE_DEFAULT = os.environ.get("REQUIRE_EMA_SLOPE", "true").lower() == "true"
EARLY_EXIT_ON_TREND_BREAK_DEFAULT = os.environ.get("EARLY_EXIT_ON_TREND_BREAK", "true").lower() == "true"
DEFAULT_MAX_HOLD_BARS = int(os.environ.get("DEFAULT_MAX_HOLD_BARS", "48"))
DEFAULT_MIN_HOLD_BARS = int(os.environ.get("DEFAULT_MIN_HOLD_BARS", "3"))
MIN_ADX_FLOOR = float(os.environ.get("MIN_ADX_FLOOR", "20.0"))
DEFAULT_VOL_MULT = float(os.environ.get("DEFAULT_VOL_MULT", "1.00"))
DEFAULT_MIN_ATR_PCT = float(os.environ.get("DEFAULT_MIN_ATR_PCT", "0.0005"))
DEFAULT_ATR_SL_MULT = float(os.environ.get("DEFAULT_ATR_SL_MULT", "1.60"))
DEFAULT_ATR_TP_MULT = float(os.environ.get("DEFAULT_ATR_TP_MULT", "2.60"))
DEFAULT_TRAILING_ACT_MULT = float(os.environ.get("DEFAULT_TRAILING_ACT_MULT", "2.00"))
DEFAULT_TRAILING_DIST_MULT = float(os.environ.get("DEFAULT_TRAILING_DIST_MULT", "1.00"))

# Circuit breakers journaliers (activés par défaut, réinitialisés chaque jour UTC)
MAX_DAILY_TRADES = int(os.environ.get("MAX_DAILY_TRADES", "12"))
MAX_DAILY_LOSSES = int(os.environ.get("MAX_DAILY_LOSSES", "0"))
MAX_CONSECUTIVE_LOSSES = int(os.environ.get("MAX_CONSECUTIVE_LOSSES", "3"))
MAX_DAILY_LOSS_PCT = float(os.environ.get("MAX_DAILY_LOSS_PCT", "3.0"))
CLOSE_POSITIONS_ON_DAILY_SL = os.environ.get("CLOSE_POSITIONS_ON_DAILY_SL", "true").lower() == "true"

# Persistance locale de l'état journalier
STATE_FILE = os.environ.get("STATE_FILE", "bot_state.json")

# Périodes indicateurs & seuils communs
EMA_FAST = 9
EMA_MEDIUM = 21
EMA_SLOW = 50
RSI_PERIOD = 7
RSI_LONG_MAX = float(os.environ.get("RSI_LONG_MAX", "45.0"))
RSI_SHORT_MIN = float(os.environ.get("RSI_SHORT_MIN", "55.0"))
RSI_LOOKBACK = int(os.environ.get("RSI_LOOKBACK", "5"))
ADX_PERIOD = 14
ATR_PERIOD = 14
VOL_SMA_PERIOD = 20

PAXG_PLACEHOLDER = "PAXG/USDC:USDC"
GOLD_SYMBOL_KEY = "IO-GOLD/USDC:USDC"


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
    risk_per_trade_pct: float
    atr_sl_mult: float
    atr_tp_mult: float
    trailing_activate_mult: float
    trailing_dist_mult: float
    fee_buffer_pct: float
    min_adx: float
    max_pullback_pct: float
    vol_mult: float
    cooldown_bars: int
    max_hold_bars: int
    utc_start_hour: int
    utc_end_hour: int
    taker_fee: float = 0.00045
    slippage_pct: float = 0.0003
    min_hold_bars: int = 0
    min_atr_abs: float = 0.0
    min_atr_pct: float = 0.0
    rsi_long_max: float | None = None
    rsi_short_min: float | None = None
    rsi_lookback: int | None = None
    require_ema_slope: bool = False
    early_exit_on_trend_break: bool = False
    enabled: bool = True


def _make_pair_cfg(
    symbol: str,
    asset_class: str,
    htf_tf: str,
    atr_sl_mult: float,
    atr_tp_mult: float,
    trailing_activate_mult: float,
    trailing_dist_mult: float,
    fee_buffer_pct: float,
    min_adx: float,
    max_pullback_pct: float,
    vol_mult: float,
    cooldown_bars: int,
    max_hold_bars: int,
    base_tf: str = "5m",
    utc_start_hour: int = 0,
    utc_end_hour: int = 24,
    target_notional: float | None = None,
    min_notional: float | None = None,
    risk_per_trade_pct: float = 1.0,
    leverage: int | None = None,
    taker_fee: float = 0.00045,
    slippage_pct: float = 0.0003,
    min_hold_bars: int = 0,
    min_atr_abs: float = 0.0,
    min_atr_pct: float = 0.0,
    rsi_long_max: float | None = None,
    rsi_short_min: float | None = None,
    rsi_lookback: int | None = None,
    require_ema_slope: bool | None = None,
    early_exit_on_trend_break: bool | None = None,
    enabled: bool = True,
) -> ScalpingPairConfig:
    act_mult = (
        float(TRAILING_ACTIVATE_MULT_OVERRIDE)
        if TRAILING_ACTIVATE_MULT_OVERRIDE
        else max(0.80, trailing_activate_mult)
    )
    dist_mult = (
        float(TRAILING_DIST_MULT_OVERRIDE)
        if TRAILING_DIST_MULT_OVERRIDE
        else max(0.50, trailing_dist_mult)
    )

    tuned_vol_mult = round(max(0.20, vol_mult * VOL_MULT_SCALE), 3)
    tuned_cooldown = max(1, cooldown_bars - max(0, COOLDOWN_REDUCTION))
    tuned_max_hold = max(4, min(max_hold_bars, DEFAULT_MAX_HOLD_BARS if max_hold_bars <= DEFAULT_MAX_HOLD_BARS else max_hold_bars))
    tuned_min_hold = max(0, int(min_hold_bars if min_hold_bars is not None else DEFAULT_MIN_HOLD_BARS))

    slope_req = REQUIRE_EMA_SLOPE_DEFAULT if require_ema_slope is None else require_ema_slope
    early_exit = EARLY_EXIT_ON_TREND_BREAK_DEFAULT if early_exit_on_trend_break is None else early_exit_on_trend_break

    tuned_fee_buffer = max(0.0010, fee_buffer_pct)
    notional_val = float(target_notional if target_notional is not None else UNIFORM_NOTIONAL)
    min_notional_val = float(min_notional if min_notional is not None else min(10.0, notional_val))
    lev_val = int(leverage if leverage is not None else LEVERAGE)

    return ScalpingPairConfig(
        symbol=symbol,
        asset_class=asset_class,
        base_tf=base_tf,
        htf_tf=htf_tf,
        htf_ema_period=50,
        leverage=lev_val,
        target_notional=notional_val,
        min_notional=min_notional_val,
        risk_per_trade_pct=float(risk_per_trade_pct),
        atr_sl_mult=atr_sl_mult,
        atr_tp_mult=atr_tp_mult,
        trailing_activate_mult=act_mult,
        trailing_dist_mult=dist_mult,
        fee_buffer_pct=tuned_fee_buffer,
        min_adx=max(0.0, float(min_adx)),
        max_pullback_pct=max_pullback_pct,
        vol_mult=tuned_vol_mult,
        cooldown_bars=tuned_cooldown,
        max_hold_bars=tuned_max_hold,
        utc_start_hour=utc_start_hour,
        utc_end_hour=utc_end_hour,
        taker_fee=float(taker_fee),
        slippage_pct=float(slippage_pct),
        min_hold_bars=tuned_min_hold,
        min_atr_abs=min_atr_abs,
        min_atr_pct=float(min_atr_pct),
        rsi_long_max=rsi_long_max,
        rsi_short_min=rsi_short_min,
        rsi_lookback=rsi_lookback,
        require_ema_slope=slope_req,
        early_exit_on_trend_break=early_exit,
        enabled=enabled,
    )


# =============================================================================
# CONFIGURATION PAIRES — BTC & IO-GOLD (Hyperliquid)
# Calibré pour capital ~100 USDC, notionnel 50 USDC, levier 5x
# =============================================================================

PAIR_CONFIGS: dict[str, ScalpingPairConfig] = {
    "BTC/USDC:USDC": _make_pair_cfg(
        symbol="BTC/USDC:USDC",
        asset_class="major",
        base_tf="5m",
        htf_tf="1h",
        atr_sl_mult=1.60,
        atr_tp_mult=2.60,
        trailing_activate_mult=2.00,
        trailing_dist_mult=1.00,
        fee_buffer_pct=0.0015,
        min_adx=20.0,
        max_pullback_pct=0.0030,
        vol_mult=1.00,
        cooldown_bars=6,
        max_hold_bars=48,
        min_hold_bars=3,
        min_atr_pct=0.0005,
        rsi_long_max=45.0,
        rsi_short_min=55.0,
        rsi_lookback=5,
        utc_start_hour=0,
        utc_end_hour=24,
        taker_fee=0.00045,
        slippage_pct=0.00020,
        leverage=5,
        target_notional=50.0,
        min_notional=10.0,
        risk_per_trade_pct=1.0,
        enabled=True,
    ),
    GOLD_SYMBOL_KEY: _make_pair_cfg(
        symbol=GOLD_SYMBOL_KEY,
        asset_class="hip3",
        base_tf="5m",
        htf_tf="1h",
        atr_sl_mult=2.20,
        atr_tp_mult=3.80,
        trailing_activate_mult=2.20,
        trailing_dist_mult=1.50,
        fee_buffer_pct=0.0022,
        min_adx=24.0,
        max_pullback_pct=0.0060,
        vol_mult=1.30,
        cooldown_bars=10,
        max_hold_bars=36,
        min_hold_bars=4,
        min_atr_pct=0.0008,
        rsi_long_max=40.0,
        rsi_short_min=60.0,
        rsi_lookback=5,
        utc_start_hour=7,
        utc_end_hour=22,
        taker_fee=0.00045,
        slippage_pct=0.00050,
        leverage=5,
        target_notional=50.0,
        min_notional=10.0,
        risk_per_trade_pct=1.0,
        enabled=ENABLE_GOLD,
    ),
}

cryptos = [s for s in PAIR_CONFIGS.keys() if PAIR_CONFIGS[s].enabled]


def roundtrip_cost_pct(cfg: ScalpingPairConfig) -> float:
    """Coût aller-retour estimé (taker + slippage x2) en fraction."""
    return 2.0 * (float(cfg.taker_fee or 0.0) + float(cfg.slippage_pct or 0.0))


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

last_trade_bar_ts = {sym: None for sym in cryptos}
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
        except Exception:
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
                    "entry_time_sec": float(m.get("entry_time_sec") or time.time()),
                    "peak_price": float(m.get("peak_price") or 0.0),
                    "trough_price": float(m.get("trough_price") or 0.0),
                    "peak_pnl_usdc": float(m.get("peak_pnl_usdc") or 0.0),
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
                "last_trade_bar_ts": {k: int(v) for k, v in last_trade_bar_ts.items() if v is not None},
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
    global daily_realized_pnl_usdc, daily_start_equity, last_trade_bar_ts, active_position_meta
    try:
        if not os.path.exists(STATE_FILE):
            return
        with open(STATE_FILE, "r") as f:
            state = json.load(f)
        today_str = str(pd.Timestamp.now("UTC").date())
        saved_day = state.get("current_day")
        saved_meta = state.get("active_position_meta", {}) or {}
        if saved_day != today_str:
            with state_lock:
                active_position_meta = {
                    k: dict(v) for k, v in saved_meta.items() if isinstance(v, dict)
                }
            print(f"ℹ️ État journalier sauvegardé ({saved_day}) ≠ aujourd'hui ({today_str}) → reset compteurs journaliers", flush=True)
            return
        with state_lock:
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
        print(
            f"♻️ État journalier restauré : {daily_trades} trades | {daily_losses} pertes | "
            f"PnL net jour {daily_realized_pnl_usdc:+.4f} USDC | Equity départ {daily_start_equity}",
            flush=True,
        )
        log_event(
            f"♻️ État restauré depuis disque : {daily_trades} trades, {daily_losses} pertes, PnL net {daily_realized_pnl_usdc:+.4f} USDC",
            is_trade=False,
        )
    except Exception as e:
        print(f"⚠️ Impossible de charger l'état journalier: {e}", flush=True)


@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "scan_phase": scan_phase,
        "last_scan_utc": last_scan_utc,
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
    err_msg = f"⚠️ Impossible d'envoyer au cerveau ({label}) : {last_err}"
    print(err_msg, flush=True)
    log_event(err_msg, is_trade=False)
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
    payload = {
        "type": "scan",
        "source": "bot.py",
        "time": now_str,
        "timestamp_utc": now_str,
        "balance": bal_val,
        "free_usdc": bal_val,
        "margin_used": round(float(used_margin_usdc or 0.0), 2),
        "positions_open": int(total_open_positions or 0),
        "max_positions": int(MAX_TOTAL_POSITIONS),
        "stake": float(UNIFORM_NOTIONAL),
        "leverage": int(LEVERAGE),
        "trades": int(trades_now or 0),
        "daily_trades": int(trades_now or 0),
        "pnl_day": round(float(pnl_day_now or 0.0), 2),
        "daily_pnl": round(float(pnl_day_now or 0.0), 2),
        "losses": int(losses_now or 0),
        "daily_losses": int(losses_now or 0),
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


def is_spot_symbol(symbol):
    try:
        ensure_markets_loaded()
        market = (exchange.markets or {}).get(symbol) or {}
        if market.get("spot") is True:
            return True
    except Exception:
        pass
    return ":" not in symbol


def _dex_key_for_symbol(symbol: str) -> str:
    base = symbol.split("/")[0].upper()
    if "-" in base:
        return base.split("-", 1)[0].lower()
    return ""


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


def _resolve_dynamic_symbol(placeholders: tuple[str, ...], keywords: tuple[str, ...], label: str):
    try:
        ensure_markets_loaded()
        markets = exchange.markets or {}
        symbols = list(markets.keys())
        candidates = [s for s in symbols if any(k in s.upper() for k in keywords)]
        if not candidates:
            return None

        perp_candidates = [
            s for s in candidates
            if (markets.get(s) or {}).get("swap") is True or ":" in s
        ]
        perp_usdc = [s for s in perp_candidates if "USDC" in s.upper()]
        spot_usdc = [s for s in candidates if "USDC" in s.upper() and s not in perp_candidates]

        if perp_usdc:
            chosen = perp_usdc[0]
            mode_txt = "PERP"
        elif perp_candidates:
            chosen = perp_candidates[0]
            mode_txt = "PERP"
        elif spot_usdc:
            chosen = spot_usdc[0]
            mode_txt = "SPOT"
        else:
            chosen = candidates[0]
            mode_txt = "SPOT" if is_spot_symbol(chosen) else "PERP"

        dex_key = _dex_key_for_symbol(chosen)
        dex_info = f" | DEX={dex_key}" if dex_key else ""

        with state_lock:
            cfg = None
            replaced_key = None
            for ph in placeholders:
                if ph in PAIR_CONFIGS:
                    cfg = PAIR_CONFIGS.pop(ph)
                    replaced_key = ph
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
                last_pair_lines.pop(replaced_key, None)
                last_pair_analysis.pop(replaced_key, None)

        msg = f"📌 Symbole {label} résolu sur Hyperliquid : {chosen} ({mode_txt}{dex_info}) | Profil synchronisé"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return chosen
    except Exception as e:
        msg = f"⚠️ Impossible de résoudre le symbole {label} : {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return None


def resolve_paxg_symbol():
    return _resolve_dynamic_symbol((PAXG_PLACEHOLDER, GOLD_SYMBOL_KEY), ("IO-GOLD", "PAXG", "GOLD", "XAU"), "PAXG/OR")


def get_free_and_total_usdc():
    if DRY_RUN:
        with state_lock:
            used_dry = sum(p.get("margin_used", 0.0) for p in dry_run_positions.values())
        free_dry = max(0.0, 108.0 - used_dry)
        return free_dry, 108.0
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
        if market.get("spot") is True or ":" not in symbol:
            return True
        dex_key = _dex_key_for_symbol(symbol)
        params = {"dex": dex_key} if dex_key else {}

        try:
            call_with_429_retry(exchange.set_leverage, leverage, symbol, params=params)
        except Exception as lev_err:
            err_txt = str(lev_err).lower()
            if "cross margin is not allowed" in err_txt or "isolated" in err_txt:
                iso_params = {"marginMode": "isolated", **params}
                if hasattr(exchange, "set_margin_mode"):
                    try:
                        call_with_429_retry(exchange.set_margin_mode, "isolated", symbol, params=params)
                    except Exception:
                        pass
                try:
                    call_with_429_retry(exchange.set_leverage, leverage, symbol, params=iso_params)
                except TypeError:
                    call_with_429_retry(exchange.set_leverage, leverage, symbol)
            else:
                raise

        msg = f"⚙️ Levier réglé à {leverage}x sur {symbol} ({market.get('id', symbol)})"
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
    if not fetch_ticker_allowed or not USE_TICKER_ON_OPEN_POS or DRY_RUN:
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


# =============================================================================
# INDICATEURS — VERSION ADAPTÉE BTC + IO-GOLD (sans lookahead)
# =============================================================================

def align_htf_to_base(df_base: pd.DataFrame, df_htf: pd.DataFrame, htf_ema_period: int) -> pd.Series:
    """
    Aligne le biais HTF sur l'index base SANS lookahead.
    Utilise ffill puis shift(1): à la barre t, seule la bougie HTF clôturée à t-epsilon est connue.
    """
    htf = df_htf.copy()
    span_htf = min(htf_ema_period, max(5, len(htf)))
    htf_col = f"HTF_EMA_{htf_ema_period}"
    htf[htf_col] = htf["close"].ewm(span=span_htf, adjust=False).mean()
    htf["HTF_BULL"] = (htf["close"] > htf[htf_col]).astype(float)

    base_idx = pd.DatetimeIndex(pd.to_datetime(df_base["timestamp"], unit="ms", utc=True))
    htf_idx = pd.DatetimeIndex(pd.to_datetime(htf["timestamp"], unit="ms", utc=True))

    htf_series = pd.Series(htf["HTF_BULL"].values, index=htf_idx)
    htf_series = htf_series[~htf_series.index.duplicated(keep="last")].sort_index()

    combined_idx = base_idx.union(htf_idx).sort_values()
    aligned = htf_series.reindex(combined_idx).ffill().reindex(base_idx)
    return aligned.shift(1).bfill().fillna(0.5).reset_index(drop=True)


def compute_scalping_indicators(df_base: pd.DataFrame, df_htf: pd.DataFrame, cfg: ScalpingPairConfig) -> pd.DataFrame:
    """
    Calcule tous les indicateurs de scalping sur la base TF,
    y compris le filtre HTF aligné sans lookahead.
    """
    df = df_base.copy()

    # --- EMAs ---
    df["EMA_9"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["EMA_21"] = df["close"].ewm(span=EMA_MEDIUM, adjust=False).mean()
    df["EMA_50"] = df["close"].ewm(span=EMA_SLOW, adjust=False).mean()

    # --- RSI de Wilder ---
    df["RSI_7"] = wilders_rsi(df["close"], RSI_PERIOD)

    # --- ATR de Wilder ---
    df["ATR_14"] = calculate_atr(df, ATR_PERIOD)

    # --- ADX de Wilder ---
    df["ADX_14"] = calculate_adx(df, df["ATR_14"], ADX_PERIOD)

    # --- Volume relatif ---
    df["VOL_SMA"] = df["volume"].rolling(window=VOL_SMA_PERIOD, min_periods=1).mean()
    df["VOL_RATIO"] = df["volume"] / df["VOL_SMA"].replace(0, np.nan)

    # --- Pullback vs EMA_21 ---
    df["PULLBACK_PCT"] = (df["close"] - df["EMA_21"]).abs() / df["EMA_21"].replace(0, np.nan)

    # --- Zones RSI pullback (évaluées sur barre close connue) ---
    rsi_long_cap = cfg.rsi_long_max if cfg.rsi_long_max is not None else RSI_LONG_MAX
    rsi_short_floor = cfg.rsi_short_min if cfg.rsi_short_min is not None else RSI_SHORT_MIN
    rsi_lb = max(1, int(cfg.rsi_lookback if cfg.rsi_lookback is not None else RSI_LOOKBACK))

    # LONG : RSI était en zone de survente récente, rebondit vers le haut
    rebound_long = (
        (df["RSI_7"].rolling(rsi_lb, min_periods=1).min() <= rsi_long_cap - 15.0)
        & (df["RSI_7"] > 22.0)
        & (df["RSI_7"] <= rsi_long_cap + 8.0)
        & (df["RSI_7"] > df["RSI_7"].shift(1))
        & (df["close"] > df["open"])
    )

    # SHORT : RSI était en zone de surachat récente, rebondit vers le bas
    rebound_short = (
        (df["RSI_7"].rolling(rsi_lb, min_periods=1).max() >= rsi_short_floor + 15.0)
        & (df["RSI_7"] < 78.0)
        & (df["RSI_7"] >= rsi_short_floor - 8.0)
        & (df["RSI_7"] < df["RSI_7"].shift(1))
        & (df["close"] < df["open"])
    )

    # --- HTF aligné SANS LOOKAHEAD ---
    df["HTF_BULL_SAFE"] = align_htf_to_base(df, df_htf, cfg.htf_ema_period)
    df["HTF_BEAR_SAFE"] = 1.0 - df["HTF_BULL_SAFE"]

    # --- Tendance courte EMA ---
    ema_bull = (df["EMA_9"] >= df["EMA_21"]) & (df["close"] >= df["EMA_50"])
    ema_bear = (df["EMA_9"] <= df["EMA_21"]) & (df["close"] <= df["EMA_50"])

    if cfg.require_ema_slope:
        ema_bull = ema_bull & (df["EMA_21"].diff() >= 0) & (df["EMA_9"].diff() >= 0)
        ema_bear = ema_bear & (df["EMA_21"].diff() <= 0) & (df["EMA_9"].diff() <= 0)

    near_ema21 = df["PULLBACK_PCT"] <= cfg.max_pullback_pct
    adx_ok = df["ADX_14"] >= cfg.min_adx
    vol_ok = df["VOL_RATIO"] >= cfg.vol_mult
    atr_abs_ok = (df["ATR_14"] >= cfg.min_atr_abs) if cfg.min_atr_abs > 0 else True
    atr_pct_ok = ((df["ATR_14"] / df["close"].replace(0, np.nan)) >= cfg.min_atr_pct) if cfg.min_atr_pct > 0 else True
    atr_ok = atr_abs_ok & atr_pct_ok

    # --- Diagnostics pour le dashboard ---
    df["DIAG_EMA_BULL"] = ema_bull
    df["DIAG_EMA_BEAR"] = ema_bear
    df["DIAG_NEAR_EMA21"] = near_ema21
    df["DIAG_REB_LONG"] = rebound_long
    df["DIAG_REB_SHORT"] = rebound_short

    # --- Signaux bruts (évalués sur barre i-1, exécution à l'open de i) ---
    df["LONG_SETUP"] = (
        (df["HTF_BULL_SAFE"] == 1.0)
        & ema_bull
        & near_ema21
        & rebound_long
        & adx_ok
        & vol_ok
        & atr_ok
    )

    df["SHORT_SETUP"] = (
        (df["HTF_BEAR_SAFE"] == 1.0)
        & ema_bear
        & near_ema21
        & rebound_short
        & adx_ok
        & vol_ok
        & atr_ok
    )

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

    exchange_upnl = pos.get("unrealized_pnl")
    if exchange_upnl is not None:
        pnl_usdc = float(exchange_upnl)
        pnl_pct = (pnl_usdc / margin) if margin > 0 else 0.0
        return pnl_pct, pnl_usdc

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
    est_roundtrip_fees_usdc = notional * roundtrip_cost_ratio if notional > 0 else 0.0
    notional_pnl_pct = (pnl_usdc / notional) if notional > 0 else 0.0
    net_notional_pnl_pct = notional_pnl_pct - roundtrip_cost_ratio
    net_pnl_usdc = pnl_usdc - est_roundtrip_fees_usdc
    return notional_pnl_pct, net_notional_pnl_pct, net_pnl_usdc, roundtrip_cost_ratio, est_roundtrip_fees_usdc


def fetch_real_close_pnl(symbol, fallback_pnl):
    if DRY_RUN or not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        return fallback_pnl, 0.0
    try:
        time.sleep(0.8)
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
                    daily_realized_pnl_usdc += realized_delta
                    if realized_delta < 0:
                        daily_losses += 1
                        consecutive_losses += 1
                    elif realized_delta > 0:
                        consecutive_losses = 0
                    pnl_now = daily_realized_pnl_usdc
                    losses_now = daily_losses

                sync_msg = (
                    f"🔄 Clôture externe détectée sur {sym} | Delta PnL net: {realized_delta:+.4f} USDC "
                    f"| PnL jour: {pnl_now:+.2f} USDC | Pertes jour: {losses_now}"
                )
                print(sync_msg, flush=True)
                log_event(sync_msg, is_trade=True)
                save_daily_state()
        except Exception as e:
            print(f"⚠️ Note: sync clôture externe impossible sur {sym}: {e}", flush=True)


def fetch_positions_snapshot():
    if DRY_RUN:
        with state_lock:
            snap = {sym: {**p} for sym, p in dry_run_positions.items()}
            meta_changed = False
            for sym in list(active_position_meta.keys()):
                if sym not in snap:
                    active_position_meta.pop(sym, None)
                    meta_changed = True
            if meta_changed:
                save_daily_state()
            return snap
    if not HL_PRIVATE_KEY or not HL_WALLET_ADDRESS:
        return {}
    with state_lock:
        current_symbols = list(cryptos)
    perp_symbols = [s for s in current_symbols if not is_spot_symbol(s)]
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
                time.sleep(0.5)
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
        with state_lock:
            for sym in list(active_position_meta.keys()):
                if sym not in snap:
                    active_position_meta.pop(sym, None)
                    missing_tracked.append(sym)

        if missing_tracked:
            for m_sym in missing_tracked:
                cancel_open_orders_for_symbol(m_sym)
            sync_external_closures(missing_tracked)
            save_daily_state()

        return snap
    except Exception as e:
        msg = f"Erreur récupération positions (snapshot): {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return snap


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
        lev = max(float((cfg.leverage if cfg else LEVERAGE) or 1.0), 1.0)
        total_margin += notional / lev
    return total_margin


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


def cancel_open_orders_for_symbol(symbol):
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
                print(f"Erreur d'annulation de l'ordre {oid} sur {symbol}: {e}", flush=True)
    except Exception as cancel_err:
        print(f"Note: Impossible de récupérer les ordres ouverts sur {symbol}: {cancel_err}", flush=True)


def place_protection_orders(symbol, side, amount, sl_price, tp_price, spot_mode):
    if DRY_RUN or spot_mode or not PLACE_EXCHANGE_SL_TP:
        return ["Suivi-Boucle"]
    placed = []
    close_side = "sell" if side == "long" else "buy"
    dex_key = _dex_key_for_symbol(symbol)
    base_params = {"reduceOnly": True}
    if dex_key:
        base_params["dex"] = dex_key

    sl_attempts = [
        ("stopLoss", "market", close_side, amount, None, {**base_params, "stopLossPrice": sl_price, "triggerPrice": sl_price}),
        ("stopLoss", "market", close_side, amount, sl_price, {**base_params, "triggerPrice": sl_price, "stopPrice": sl_price}),
        ("stop", "market", close_side, amount, sl_price, {**base_params, "triggerPrice": sl_price}),
    ]
    sl_errors = []
    for otype, omode, oside, oamt, opx, oparams in sl_attempts:
        try:
            resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
            if resp and (resp.get("id") or resp.get("info")):
                placed.append(f"SL@{sl_price}")
                break
        except Exception as exc:
            sl_errors.append(str(exc))
            continue

    tp_attempts = [
        ("limit", "limit", close_side, amount, tp_price, {**base_params, "postOnly": True}),
        ("takeProfit", "market", close_side, amount, None, {**base_params, "takeProfitPrice": tp_price, "triggerPrice": tp_price}),
        ("takeProfit", "market", close_side, amount, tp_price, {**base_params, "triggerPrice": tp_price}),
    ]
    tp_errors = []
    tp_maker_ok = False
    for otype, omode, oside, oamt, opx, oparams in tp_attempts:
        try:
            resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
            if resp and (resp.get("id") or resp.get("info")):
                if otype == "limit":
                    placed.append(f"TP-mk@{tp_price}")
                    tp_maker_ok = True
                else:
                    placed.append(f"TP@{tp_price}")
                break
        except Exception as exc:
            tp_errors.append(str(exc))
            continue

    if not placed:
        warn = (
            f"⚠️ Ordres conditionnels natifs non posés sur {symbol} ({dex_key or 'main'}) -> "
            f"repli Suivi-Boucle actif (SL/TP vérifiés uniquement par la boucle)."
        )
        print(warn, flush=True)
        log_event(warn, is_trade=False)
        send_telegram_message(warn)
        return ["Suivi-Boucle"]

    if not any(tag.startswith("SL@") for tag in placed) and sl_errors:
        log_event(f"ℹ️ SL natif non posé sur {symbol} (suivi en boucle actif): {sl_errors[-1][:100]}", is_trade=False)
    if not any(tag.startswith("TP") for tag in placed) and tp_errors:
        log_event(f"ℹ️ TP natif non posé sur {symbol} (suivi en boucle actif): {tp_errors[-1][:100]}", is_trade=False)
    if not tp_maker_ok and any(tag.startswith("TP@") for tag in placed):
        log_event(f"ℹ️ TP limit maker refusé sur {symbol} → fallback market (frais taker)", is_trade=False)

    return placed


def sync_trailing_sl_on_exchange(symbol, side, amount, new_sl_price, tp_price, spot_mode, prev_synced_sl=None):
    if DRY_RUN or spot_mode or not PLACE_EXCHANGE_SL_TP:
        return False
    try:
        sl_prec = float(exchange.price_to_precision(symbol, new_sl_price))
        tp_prec = float(exchange.price_to_precision(symbol, tp_price))
    except Exception:
        sl_prec = float(new_sl_price)
        tp_prec = float(tp_price)

    if prev_synced_sl is not None and float(prev_synced_sl) > 0:
        rel_diff = abs(sl_prec - float(prev_synced_sl)) / float(prev_synced_sl)
        if rel_diff < max(0.0002, TRAILING_SYNC_MIN_DELTA_PCT):
            return False

    cancel_open_orders_for_symbol(symbol)
    place_protection_orders(symbol, side, amount, sl_prec, tp_prec, spot_mode)
    msg_sync = f"🛡️ Trailing SL synchronisé sur {symbol}: {sl_prec}$ (TP {tp_prec}$)"
    print(msg_sync, flush=True)
    log_event(msg_sync, is_trade=False)
    envoyer_au_cerveau("TRAIL_SL", symbol, f"SL mis à jour @ {sl_prec:.2f}$", last_free_usdc)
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

    try:
        limit_px = float(exchange.price_to_precision(symbol, raw_px))
    except Exception:
        limit_px = raw_px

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
            log_event(f"ℹ️ Entrée maker {side} rejetée sur {symbol} (pas de confirmation)", is_trade=False)
            return False, price, 0.0, None
        order_id = resp.get("id")
    except Exception as e:
        msg = str(e).lower()
        if "post only" in msg or "would take" in msg or "cross" in msg:
            log_event(f"ℹ️ Entrée maker {side} refusée sur {symbol} (prix crossing)", is_trade=False)
        else:
            log_event(f"⚠️ Erreur entrée maker {side} sur {symbol}: {e}", is_trade=False)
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

    try:
        fetch_params = {"dex": dex_key} if dex_key else {}
        o = call_with_429_retry(exchange.fetch_order, order_id, symbol, params=fetch_params, max_retries=1, base_delay=1.5)
        f_amt = float(o.get("filled") or 0.0)
        f_avg = float(o.get("average") or o.get("price") or 0.0)
        if f_amt > 0:
            filled_amt = f_amt
            if f_avg > 0:
                avg_px = f_avg
    except Exception:
        pass

    if filled_amt > 0:
        return True, avg_px, filled_amt, order_id
    return False, price, 0.0, order_id


def execute_entry_order(symbol, side, amount, live_price, dex_key, spot_mode):
    if DRY_RUN:
        return True, live_price, amount, None, ""

    if USE_MAKER_ENTRY and not spot_mode:
        ok, avg, filled, oid = place_limit_maker_entry(symbol, side, amount, live_price, dex_key)
        if ok and filled > 0:
            return True, avg, filled, oid, ""
        if not MAKER_FALLBACK_MARKET:
            log_event(f"⏸️ Entrée maker {side} non remplie sur {symbol} → signal abandonné", is_trade=False)
            return False, live_price, 0.0, oid, "Entrée maker non remplie"
        log_event(f"⚡ Repli market activé pour entrée {side} sur {symbol}", is_trade=False)

    order_side = "buy" if side == "long" else "sell"
    params = {"slippage": MARKET_SLIPPAGE}
    if dex_key:
        params["dex"] = dex_key
    resp = call_with_429_retry(exchange.create_order, symbol, "market", order_side, amount, live_price, params=params)
    if not resp or (not resp.get("id") and not resp.get("info")):
        return False, live_price, 0.0, None, "Ordre market non confirmé"
    avg = float(resp.get("average") or resp.get("price") or live_price)
    if avg <= 0:
        avg = live_price
    filled = float(resp.get("filled") or 0.0)
    if filled <= 0:
        filled = amount
    return True, avg, filled, resp.get("id"), ""


def close_position(symbol, pos, reason, price, pnl_pct, real_pnl_usdc, closed_bar_ts=None, balance_hint=None):
    global daily_losses, consecutive_losses, daily_realized_pnl_usdc

    side = pos["side"]
    contracts = float(pos["contracts"])
    spot_mode = is_spot_symbol(symbol)
    cfg = PAIR_CONFIGS.get(symbol) or next(iter(PAIR_CONFIGS.values()))

    try:
        if DRY_RUN:
            with state_lock:
                dry_run_positions.pop(symbol, None)
        else:
            live_pos = get_open_position(symbol, current_price=price, snapshot=None)
            if not live_pos or float(live_pos.get("contracts") or 0.0) <= 0:
                cancel_open_orders_for_symbol(symbol)
                with state_lock:
                    active_position_meta.pop(symbol, None)
                    if closed_bar_ts is not None:
                        last_trade_bar_ts[symbol] = closed_bar_ts
                sync_external_closures([symbol])
                info_msg = f"ℹ️ Position {symbol} déjà clôturée sur Hyperliquid (synchronisation état effectuée)."
                print(info_msg, flush=True)
                log_event(info_msg, is_trade=False)
                save_daily_state()
                return info_msg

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
                        active_position_meta.pop(symbol, None)
                        if closed_bar_ts is not None:
                            last_trade_bar_ts[symbol] = closed_bar_ts
                    sync_external_closures([symbol])
                    info_msg = f"ℹ️ Position {symbol} déjà fermée à l'instant sur Hyperliquid (reduceOnly ignoré)."
                    print(info_msg, flush=True)
                    log_event(info_msg, is_trade=False)
                    save_daily_state()
                    return info_msg
                raise

        net_real_pnl = real_pnl_usdc
        used_fee = 0.0
        fee_source = "estimation"

        if not DRY_RUN:
            fetched_net, fetched_fee = fetch_real_close_pnl(symbol, fallback_pnl=real_pnl_usdc)
            if fetched_fee > 0.0 or fetched_net != real_pnl_usdc:
                net_real_pnl = fetched_net
                used_fee = fetched_fee
                fee_source = "réel"

        if fee_source == "estimation":
            notional_est = float(pos.get("notional") or 0.0)
            if notional_est <= 0:
                notional_est = contracts * price
            roundtrip_cost_ratio = roundtrip_cost_pct(cfg)
            used_fee = notional_est * roundtrip_cost_ratio
            net_real_pnl = real_pnl_usdc - used_fee

        direction_label = "LONG" if side == "long" else "SHORT"
        with state_lock:
            active_position_meta.pop(symbol, None)
            if closed_bar_ts is not None:
                last_trade_bar_ts[symbol] = closed_bar_ts
            daily_realized_pnl_usdc += net_real_pnl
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
            f"Taille: {contracts} | Prix estimé: {price}$ | "
            f"PnL brut: {real_pnl_usdc:+.4f} USDC | Frais ({fee_source}): -{used_fee:.4f} USDC | "
            f"PnL NET: {net_real_pnl:+.4f} USDC ({pnl_pct * 100:+.2f}%)\n"
            f"PnL jour net: {pnl_day_now:+.2f} USDC | Pertes enregistrées jour: {losses_now}"
        )
        print(msg, flush=True)
        log_event(
            f"{prefix}FERMETURE {direction_label} ({reason}) {symbol} @ {price}$ | "
            f"Brut {real_pnl_usdc:+.4f} → NET {net_real_pnl:+.4f} USDC (frais {used_fee:.4f}, {fee_source})",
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
        log_event(f"📊 Trade loggué dans {TRADES_LOG_FILE}", is_trade=False)
        save_daily_state()
        return f"🔒 Position {direction_label} clôturée ({reason}) sur {symbol}"

    except Exception as e:
        error_msg = f"🚨 ÉCHEC CRITIQUE DE CLÔTURE sur {symbol} ({side}) : {e}. VÉRIFIEZ MANUELLEMENT SUR HYPERLIQUID !"
        print(error_msg, flush=True)
        log_event(error_msg, is_trade=True)
        send_telegram_message(error_msg)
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


def calculate_position_notional_and_size(symbol: str, live_price: float, free_usdc: float, equity_ref: float, sl_dist_ratio: float, cfg: ScalpingPairConfig, spot_mode: bool):
    eff_lev = 1 if spot_mode else max(cfg.leverage, LEVERAGE, 1)
    max_affordable_notional = free_usdc * eff_lev * 0.98
    if max_affordable_notional < cfg.min_notional:
        return 0.0, 0.0, f"Marge insuffisante ({max_affordable_notional:.2f} < {cfg.min_notional:.2f} USDC)"

    desired_notional = min(cfg.target_notional, max_affordable_notional)
    desired_notional = max(desired_notional, cfg.min_notional)
    final_notional = min(desired_notional, max_affordable_notional)

    raw_amount = final_notional / live_price
    if DRY_RUN:
        amount = round(raw_amount, 6)
    else:
        amount = float(exchange.amount_to_precision(symbol, raw_amount))

    if amount <= 0:
        return 0.0, 0.0, f"Quantité arrondie à 0 sur {symbol}"

    actual_notional = amount * live_price
    if actual_notional < cfg.min_notional * 0.98:
        return 0.0, 0.0, f"Notionnel trop faible ({actual_notional:.2f} < {cfg.min_notional:.2f} USDC)"

    required_margin = 0.0 if spot_mode else (actual_notional / eff_lev)
    if free_usdc < required_margin:
        return 0.0, 0.0, f"Solde insuffisant ({free_usdc:.2f} < {required_margin:.2f} USDC)"

    return amount, required_margin, ""


def _build_missing_filters_summary(closed, cfg: ScalpingPairConfig, htf_bull: bool, htf_bear: bool, adx: float, vol_ratio: float, atr: float, atr_pct: float) -> str:
    ema_bull = bool(closed.get("DIAG_EMA_BULL", False))
    ema_bear = bool(closed.get("DIAG_EMA_BEAR", False))
    near_ema21 = bool(closed.get("DIAG_NEAR_EMA21", False))
    reb_long = bool(closed.get("DIAG_REB_LONG", False))
    reb_short = bool(closed.get("DIAG_REB_SHORT", False))

    missing_long = []
    if not htf_bull:
        missing_long.append("HTF!=BULL")
    if not ema_bull:
        missing_long.append("EMA_BULL")
    if not near_ema21:
        missing_long.append("PB")
    if not reb_long:
        missing_long.append("RSI_LONG")

    missing_short = []
    if not htf_bear:
        missing_short.append("HTF!=BEAR")
    if not ema_bear:
        missing_short.append("EMA_BEAR")
    if not near_ema21:
        missing_short.append("PB")
    if not reb_short:
        missing_short.append("RSI_SHORT")

    common_missing = []
    if adx < cfg.min_adx:
        common_missing.append(f"ADX<{cfg.min_adx:.1f}")
    if vol_ratio < cfg.vol_mult:
        common_missing.append(f"VOL<{cfg.vol_mult:.2f}x")
    if cfg.min_atr_abs > 0 and atr < cfg.min_atr_abs:
        common_missing.append("ATR")
    if cfg.min_atr_pct > 0 and atr_pct < cfg.min_atr_pct:
        common_missing.append(f"ATR%<{cfg.min_atr_pct*100:.2f}%")

    l_txt = "OK" if not missing_long else ",".join(missing_long)
    s_txt = "OK" if not missing_short else ",".join(missing_short)
    c_txt = f" | Commun:[{','.join(common_missing)}]" if common_missing else ""
    return f"Blocage L:[{l_txt}] | S:[{s_txt}]{c_txt}"


def check_signal(symbol, free_usdc, equity_ref=None, daily_stop_active=False, total_open_positions=0, positions_snapshot=None, used_margin_usdc=0.0):
    global daily_trades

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

        if not cfg.enabled:
            line = f"⏸️ Paire désactivée ({symbol}) pour préserver le capital"
            analysis["status"] = "Désactivée"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        ensure_markets_loaded()
        if not DRY_RUN and symbol not in exchange.markets:
            line = f"⚠️ Marché {symbol} absent sur Hyperliquid"
            analysis["status"] = "Marché absent"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        spot_mode = is_spot_symbol(symbol)
        eff_leverage = 1 if spot_mode else max(cfg.leverage, LEVERAGE, 1)
        dex_key = _dex_key_for_symbol(symbol)
        min_bars_req = 20 if dex_key else 80

        ohlcv_base = _fetch_ohlcv_safe(symbol, timeframe=cfg.base_tf, limit=250, dex_key=dex_key)
        if not ohlcv_base or len(ohlcv_base) < min_bars_req:
            got_len = len(ohlcv_base) if ohlcv_base else 0
            line = f"❌ Pas assez de données ({cfg.base_tf}: {got_len}/{min_bars_req}) pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        df_base = pd.DataFrame(ohlcv_base, columns=["timestamp", "open", "high", "low", "close", "volume"])

        time.sleep(0.35)
        htf_limit = cfg.htf_ema_period + 30
        ohlcv_htf = _fetch_ohlcv_safe(symbol, timeframe=cfg.htf_tf, limit=htf_limit, dex_key=dex_key)
        if not ohlcv_htf or len(ohlcv_htf) < 3:
            df_htf = df_base.copy()
        else:
            df_htf = pd.DataFrame(ohlcv_htf, columns=["timestamp", "open", "high", "low", "close", "volume"])

        df = compute_scalping_indicators(df_base, df_htf, cfg)

        closed = df.iloc[-2]
        signal_bar_ts = int(closed["timestamp"])
        current_bar_ts = int(df.iloc[-1]["timestamp"])
        forming_close = float(df.iloc[-1]["close"])
        closed_price = float(closed["close"])

        with state_lock:
            has_dry_pos = symbol in dry_run_positions
        has_open_pos = bool((positions_snapshot or {}).get(symbol)) or has_dry_pos
        live_price = get_current_price(symbol, forming_close, fetch_ticker_allowed=True if has_open_pos else False)

        atr = float(closed["ATR_14"]) if pd.notna(closed["ATR_14"]) else 0.0
        rsi7 = float(closed["RSI_7"]) if pd.notna(closed["RSI_7"]) else 50.0
        adx = float(closed["ADX_14"]) if pd.notna(closed["ADX_14"]) else 0.0
        vol_ratio = float(closed["VOL_RATIO"]) if pd.notna(closed["VOL_RATIO"]) else 0.0
        ema9 = float(closed["EMA_9"])
        ema21 = float(closed["EMA_21"])
        ema50 = float(closed["EMA_50"])
        htf_bull = float(closed["HTF_BULL_SAFE"]) == 1.0 if pd.notna(closed["HTF_BULL_SAFE"]) else False
        htf_bear = float(closed["HTF_BEAR_SAFE"]) == 1.0 if pd.notna(closed["HTF_BEAR_SAFE"]) else False

        if atr <= 0 or closed_price <= 0 or live_price <= 0:
            line = f"⚠️ Données ATR ou prix invalides pour {symbol}"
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
            _, net_notional_pnl_pct, net_pnl_usdc, _, est_roundtrip_fees = compute_notional_net_pnl(pos, real_pnl_usdc, cfg)
            min_net_exit_req = max(MIN_NET_PROFIT_EXIT_USDC, est_roundtrip_fees * 0.25)

            atr_sl_px = entry * (1.0 - sl_dist_ratio) if side == "long" else entry * (1.0 + sl_dist_ratio)
            if MAX_LOSS_PER_TRADE_USDC > 0:
                usdc_sl_px = compute_usdc_sl_price(side, entry, contracts, MAX_LOSS_PER_TRADE_USDC)
                default_init_sl = max(usdc_sl_px, atr_sl_px) if side == "long" else min(usdc_sl_px, atr_sl_px)
            else:
                default_init_sl = atr_sl_px

            now_sec = time.time()
            with state_lock:
                meta = active_position_meta.setdefault(symbol, {
                    "side": side,
                    "entry_price": entry,
                    "entry_bar_ts": signal_bar_ts,
                    "entry_time_sec": now_sec,
                    "peak_price": entry,
                    "trough_price": entry,
                    "peak_pnl_usdc": max(0.0, real_pnl_usdc),
                    "trailing_active": False,
                    "initial_sl_price": default_init_sl,
                    "last_synced_sl": None,
                })
                entry_bar_ts = meta.get("entry_bar_ts", signal_bar_ts)
                entry_time_sec = float(meta.get("entry_time_sec") or now_sec)
                init_sl = float(meta.get("initial_sl_price") or default_init_sl)
                last_synced_sl = meta.get("last_synced_sl")
                peak_pnl_prev = float(meta.get("peak_pnl_usdc") or 0.0)
                trailing_active = bool(meta.get("trailing_active", False))

            tf_sec = max(tf_to_seconds(cfg.base_tf), 60)
            bars_elapsed = elapsed_bars_between(entry_bar_ts, current_bar_ts, tf_sec)
            sec_elapsed = max(0.0, now_sec - entry_time_sec)
            req_min_bars = max(int(cfg.min_hold_bars or 0), int(DEFAULT_MIN_HOLD_BARS or 0))
            min_hold_ok = (bars_elapsed >= req_min_bars) and (sec_elapsed >= MIN_HOLD_SECONDS)
            tp_min_time_ok = (bars_elapsed >= req_min_bars) and (sec_elapsed >= MIN_HOLD_SECONDS)

            analysis["status"] = f"Position {side.upper()} ({bars_elapsed}/{cfg.max_hold_bars}b)"
            analysis["setup"] = f"Entrée {entry}$ | PnL {real_pnl_usdc:+.4f}$ ({pnl_pct*100:+.2f}%)"

            if MAX_LOSS_PER_TRADE_USDC > 0 and real_pnl_usdc <= -abs(MAX_LOSS_PER_TRADE_USDC):
                line = close_position(
                    symbol,
                    pos,
                    f"Stop Loss -{abs(MAX_LOSS_PER_TRADE_USDC):.2f} USDC",
                    live_price,
                    pnl_pct,
                    real_pnl_usdc,
                    signal_bar_ts,
                    balance_hint=free_usdc,
                )
                analysis["status"] = f"Clôturée (SL -{abs(MAX_LOSS_PER_TRADE_USDC):.2f}$)"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

            activate_threshold = float(cfg.fee_buffer_pct or 0.0015) * 2.0
            trail_dist = max(float(cfg.trailing_dist_mult or DEFAULT_TRAILING_DIST_MULT), 0.1) * atr

            if side == "long":
                with state_lock:
                    peak = max(float(meta.get("peak_price", entry)), live_price)
                    meta["peak_price"] = peak
                    new_peak_pnl = max(peak_pnl_prev, real_pnl_usdc)
                    meta["peak_pnl_usdc"] = new_peak_pnl
                    if not trailing_active and net_notional_pnl_pct >= activate_threshold and net_pnl_usdc > min_net_exit_req:
                        trailing_active = True
                        meta["trailing_active"] = True
                    elif TRAILING_ACTIVATE_USDC > 0 and new_peak_pnl >= TRAILING_ACTIVATE_USDC:
                        trailing_active = True
                        meta["trailing_active"] = True

                sl_price = init_sl
                tp_price = entry * (1.0 + tp_dist_ratio)
                sl_label = "SL ATR"

                if trailing_active:
                    new_trail = peak - trail_dist
                    if new_trail > sl_price:
                        sl_price = new_trail
                        sl_label = f"Trailing ATR ({cfg.trailing_dist_mult}x)"
                        synced = sync_trailing_sl_on_exchange(
                            symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode, prev_synced_sl=last_synced_sl
                        )
                        if synced:
                            with state_lock:
                                meta["last_synced_sl"] = sl_price
                            save_daily_state()

                    if min_hold_ok and live_price <= sl_price and net_pnl_usdc > min_net_exit_req:
                        line = close_position(
                            symbol,
                            pos,
                            f"Trailing Stop ATR ({sl_price:.2f}$)",
                            live_price,
                            pnl_pct,
                            real_pnl_usdc,
                            signal_bar_ts,
                            balance_hint=free_usdc,
                        )
                        analysis["status"] = "Clôturée (Trailing)"
                        analysis["detail"] = line
                        return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if live_price >= tp_price and tp_min_time_ok and net_pnl_usdc > 0:
                    line = close_position(symbol, pos, "Take-Profit Rapide", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (TP)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if min_hold_ok and live_price <= sl_price:
                    line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = f"Clôturée ({sl_label})"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                trend_broken = (ema9 < ema21) or (not htf_bull)
                if cfg.early_exit_on_trend_break and min_hold_ok and trend_broken and net_notional_pnl_pct > 0 and net_pnl_usdc > min_net_exit_req:
                    line = close_position(symbol, pos, "Sortie Tendance/HTF", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (Tendance)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if bars_elapsed >= cfg.max_hold_bars:
                    line = close_position(symbol, pos, f"Temps max ({cfg.max_hold_bars}b)", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (Temps max)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                line = (
                    f"🟢 LONG {symbol} [{cfg.base_tf}/{cfg.htf_tf}] | Taille: {pos['contracts']} | Entrée: {entry}$ | "
                    f"Actuel: {live_price}$ | PnL: {real_pnl_usdc:+.4f}$ ({pnl_pct*100:+.2f}%) | {sl_label} @ {sl_price:.4f}$"
                )
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

            else:
                with state_lock:
                    trough = min(float(meta.get("trough_price", entry)), live_price)
                    meta["trough_price"] = trough
                    new_peak_pnl = max(peak_pnl_prev, real_pnl_usdc)
                    meta["peak_pnl_usdc"] = new_peak_pnl
                    if not trailing_active and net_notional_pnl_pct >= activate_threshold and net_pnl_usdc > min_net_exit_req:
                        trailing_active = True
                        meta["trailing_active"] = True
                    elif TRAILING_ACTIVATE_USDC > 0 and new_peak_pnl >= TRAILING_ACTIVATE_USDC:
                        trailing_active = True
                        meta["trailing_active"] = True

                sl_price = init_sl
                tp_price = entry * (1.0 - tp_dist_ratio)
                sl_label = "SL ATR"

                if trailing_active:
                    new_trail = trough + trail_dist
                    if new_trail < sl_price:
                        sl_price = new_trail
                        sl_label = f"Trailing ATR ({cfg.trailing_dist_mult}x)"
                        synced = sync_trailing_sl_on_exchange(
                            symbol, side, float(pos["contracts"]), sl_price, tp_price, spot_mode, prev_synced_sl=last_synced_sl
                        )
                        if synced:
                            with state_lock:
                                meta["last_synced_sl"] = sl_price
                            save_daily_state()

                    if min_hold_ok and live_price >= sl_price and net_pnl_usdc > min_net_exit_req:
                        line = close_position(
                            symbol,
                            pos,
                            f"Trailing Stop ATR ({sl_price:.2f}$)",
                            live_price,
                            pnl_pct,
                            real_pnl_usdc,
                            signal_bar_ts,
                            balance_hint=free_usdc,
                        )
                        analysis["status"] = "Clôturée (Trailing)"
                        analysis["detail"] = line
                        return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if live_price <= tp_price and tp_min_time_ok and net_pnl_usdc > 0:
                    line = close_position(symbol, pos, "Take-Profit Rapide", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (TP)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if min_hold_ok and live_price >= sl_price:
                    line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = f"Clôturée ({sl_label})"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                trend_broken = (ema9 > ema21) or (not htf_bear)
                if cfg.early_exit_on_trend_break and min_hold_ok and trend_broken and net_notional_pnl_pct > 0 and net_pnl_usdc > min_net_exit_req:
                    line = close_position(symbol, pos, "Sortie Tendance/HTF", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (Tendance)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                if bars_elapsed >= cfg.max_hold_bars:
                    line = close_position(symbol, pos, f"Temps max ({cfg.max_hold_bars}b)", live_price, pnl_pct, real_pnl_usdc, signal_bar_ts, balance_hint=free_usdc)
                    analysis["status"] = "Clôturée (Temps max)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), used_margin_usdc, analysis

                line = (
                    f"🔻 SHORT {symbol} [{cfg.base_tf}/{cfg.htf_tf}] | Taille: {pos['contracts']} | Entrée: {entry}$ | "
                    f"Actuel: {live_price}$ | PnL: {real_pnl_usdc:+.4f}$ ({pnl_pct*100:+.2f}%) | {sl_label} @ {sl_price:.4f}$"
                )
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if daily_stop_active:
            line = f"🛑 Stop journalier actif sur {symbol} (aucune nouvelle entrée)"
            analysis["status"] = "Stop journalier"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        utc_hour_now = int(pd.Timestamp.now("UTC").hour)
        if not is_within_utc_window(utc_hour_now, cfg.utc_start_hour, cfg.utc_end_hour):
            line = f"🕒 Hors fenêtre UTC ({cfg.utc_start_hour}h-{cfg.utc_end_hour}h) sur {symbol}"
            analysis["status"] = "Hors horaire"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        long_setup = bool(closed["LONG_SETUP"])
        short_setup = (not spot_mode) and bool(closed["SHORT_SETUP"])
        diag_summary = _build_missing_filters_summary(closed, cfg, htf_bull, htf_bear, adx, vol_ratio, atr, atr_pct)

        if long_setup:
            setup_label = f"Scalp LONG ({cfg.base_tf}/{cfg.htf_tf} | {cfg.asset_class})"
        elif short_setup:
            setup_label = f"Scalp SHORT ({cfg.base_tf}/{cfg.htf_tf} | {cfg.asset_class})"
        else:
            htf_txt = "HTF HAUSSE" if htf_bull else ("HTF BAISSE" if htf_bear else "HTF NEUTRE")
            ema_txt = "EMA 9>=21" if (ema9 >= ema21) else ("EMA 9<=21" if (ema9 <= ema21) else "EMA mixtes")
            pb_pct = float(closed["PULLBACK_PCT"]) * 100 if pd.notna(closed["PULLBACK_PCT"]) else 0.0
            setup_label = f"Aucun ({htf_txt} | {ema_txt} | PB {pb_pct:.2f}%)"

        analysis["setup"] = setup_label

        if MAX_POSITIONS_PER_SYMBOL <= 0:
            line = f"🛑 Positions désactivées sur {symbol}"
            analysis["status"] = "Désactivé"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if MAX_TOTAL_POSITIONS > 0 and total_open_positions >= MAX_TOTAL_POSITIONS:
            line = f"⏸️ Plafond {MAX_TOTAL_POSITIONS} trades simultanés atteint sur {symbol} (recherche active dès clôture)"
            analysis["status"] = f"Max {MAX_TOTAL_POSITIONS} trades actifs"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        with state_lock:
            last_ts = last_trade_bar_ts.get(symbol)
        if last_ts is not None:
            tf_sec = max(tf_to_seconds(cfg.base_tf), 60)
            bars_since = elapsed_bars_between(last_ts, current_bar_ts, tf_sec)
            if bars_since < cfg.cooldown_bars:
                rem_bars = cfg.cooldown_bars - bars_since
                line = f"⏳ Cooldown ({rem_bars} bougies {cfg.base_tf}) sur {symbol} | {setup_label}"
                analysis["status"] = f"Cooldown ({rem_bars}b)"
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if cfg.min_atr_abs > 0 and atr < cfg.min_atr_abs:
            line = f"🧊 ATR trop faible ({atr:.4f}$ < {cfg.min_atr_abs:.4f}$) sur {symbol} | {setup_label} | {diag_summary}"
            analysis["status"] = "ATR faible"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if cfg.min_atr_pct > 0 and atr_pct < cfg.min_atr_pct:
            line = (
                f"🧊 ATR% trop faible ({atr_pct*100:.3f}% < {cfg.min_atr_pct*100:.3f}%) sur {symbol} "
                f"| {setup_label} | {diag_summary}"
            )
            analysis["status"] = "ATR% faible"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if adx < cfg.min_adx:
            line = f"😴 ADX faible ({adx:.1f} < {cfg.min_adx:.1f}) sur {symbol} | {setup_label} | {diag_summary}"
            analysis["status"] = "ADX insuffisant"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if vol_ratio < cfg.vol_mult:
            line = f"🔇 Volume faible ({vol_ratio:.2f}x < {cfg.vol_mult:.2f}x) sur {symbol} | {setup_label} | {diag_summary}"
            analysis["status"] = "Volume faible"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        if not (long_setup or short_setup):
            line = f"⚪ Veille {symbol} [{cfg.base_tf}] | Prix: {live_price}$ | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x | {setup_label} | {diag_summary}"
            analysis["status"] = "Veille (aucun trade)"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        analysis["price"] = round(live_price, 4)

        amount, required_margin, size_err = calculate_position_notional_and_size(
            symbol=symbol,
            live_price=live_price,
            free_usdc=free_usdc,
            equity_ref=equity_ref,
            sl_dist_ratio=sl_dist_ratio,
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
            line = (
                f"🛡️ Plafond marge cumulée ({MAX_MARGIN_USAGE_PCT:.0f}%) atteint : "
                f"{used_margin_usdc + required_margin:.2f} > {max_margin_budget:.2f} USDC sur {symbol}"
            )
            analysis["status"] = "Plafond marge"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, used_margin_usdc, analysis

        entry_now_sec = time.time()

        if long_setup:
            sl_raw = compute_usdc_sl_price("long", live_price, amount, MAX_LOSS_PER_TRADE_USDC) if MAX_LOSS_PER_TRADE_USDC > 0 else live_price * (1.0 - sl_dist_ratio)
            tp_raw = live_price * (1.0 + tp_dist_ratio)
            sl_val = float(exchange.price_to_precision(symbol, sl_raw)) if not DRY_RUN else round(sl_raw, 6)
            tp_val = float(exchange.price_to_precision(symbol, tp_raw)) if not DRY_RUN else round(tp_raw, 6)

            if DRY_RUN:
                with state_lock:
                    dry_run_positions[symbol] = {
                        "side": "long",
                        "contracts": amount,
                        "entry_price": live_price,
                        "margin_used": required_margin,
                    }
                    active_position_meta[symbol] = {
                        "side": "long",
                        "entry_price": live_price,
                        "entry_bar_ts": signal_bar_ts,
                        "entry_time_sec": entry_now_sec,
                        "peak_price": live_price,
                        "trough_price": live_price,
                        "peak_pnl_usdc": 0.0,
                        "trailing_active": False,
                        "initial_sl_price": sl_val,
                        "last_synced_sl": sl_val,
                    }
                    last_trade_bar_ts[symbol] = signal_bar_ts
                    daily_trades += 1
                free_usdc = max(0.0, free_usdc - required_margin)
                used_margin_usdc += required_margin
                if not spot_mode:
                    total_open_positions += 1
                msg = f"🧪 [DRY_RUN] ENTRÉE LONG [{cfg.base_tf}/{cfg.htf_tf}] sur {symbol} @ {live_price}$ | Taille: {amount} (~{amount * live_price:.2f}$) | SL {sl_val}$ / TP {tp_val}$"
                save_daily_state()
                avg_px = live_price
                active_amt = amount
            else:
                ok, avg_px, active_amt, order_id, err = execute_entry_order(
                    symbol, "long", amount, live_price, dex_key, spot_mode
                )
                if not ok:
                    line = f"⏸️ Entrée LONG abandonnée sur {symbol} ({err})"
                    analysis["status"] = "Entrée non remplie"
                    analysis["detail"] = line
                    log_event(line, is_trade=False)
                    return line, free_usdc, total_open_positions, used_margin_usdc, analysis

                sl_calc = compute_usdc_sl_price("long", avg_px, active_amt, MAX_LOSS_PER_TRADE_USDC) if MAX_LOSS_PER_TRADE_USDC > 0 else avg_px * (1.0 - sl_dist_ratio)
                sl_val = float(exchange.price_to_precision(symbol, sl_calc))
                tp_val = float(exchange.price_to_precision(symbol, avg_px * (1.0 + tp_dist_ratio)))

                prot_tags = place_protection_orders(symbol, "long", active_amt, sl_val, tp_val, spot_mode)
                prot_txt = f" | Protections: {', '.join(prot_tags)}" if prot_tags else ""

                with state_lock:
                    active_position_meta[symbol] = {
                        "side": "long",
                        "entry_price": avg_px,
                        "entry_bar_ts": signal_bar_ts,
                        "entry_time_sec": entry_now_sec,
                        "peak_price": max(avg_px, live_price),
                        "trough_price": min(avg_px, live_price),
                        "peak_pnl_usdc": 0.0,
                        "trailing_active": False,
                        "initial_sl_price": sl_val,
                        "last_synced_sl": sl_val,
                    }
                    last_trade_bar_ts[symbol] = signal_bar_ts
                    daily_trades += 1
                if not spot_mode:
                    total_open_positions += 1
                free_usdc = max(0.0, free_usdc - required_margin)
                used_margin_usdc += required_margin
                save_daily_state()

                msg = (
                    f"⚡ ORDRE LONG EXÉCUTÉ [{cfg.base_tf}/{cfg.htf_tf}] sur {symbol} @ {avg_px}$\n"
                    f"Taille: {active_amt} (~{active_amt * avg_px:.2f} USDC @ {eff_leverage}x) | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x\n"
                    f"SL: {sl_val}$ | TP: {tp_val}$ (+{tp_dist_ratio*100:.2f}%){prot_txt}"
                )

            exec_px = avg_px
            exec_amt = active_amt
            log_event(f"OUVERTURE LONG [{cfg.base_tf}] {symbol} @ {exec_px}$ | Taille {exec_amt} (~{exec_amt * exec_px:.2f}$) | SL {sl_val}$ / TP {tp_val}$", is_trade=True)
            send_telegram_message(msg)

            try:
                envoyer_au_cerveau("BUY", symbol, f"Scalp LONG @ {exec_px}$ ({eff_leverage}x)", free_usdc)
            except Exception as e:
                print(f"⚠️ Erreur d'envoi au cerveau (Long) : {e}", flush=True)

            analysis["status"] = "Trade LONG ouvert"
            analysis["detail"] = msg
            return msg, free_usdc, total_open_positions, used_margin_usdc, analysis

        if short_setup:
            sl_raw = compute_usdc_sl_price("short", live_price, amount, MAX_LOSS_PER_TRADE_USDC) if MAX_LOSS_PER_TRADE_USDC > 0 else live_price * (1.0 + sl_dist_ratio)
            tp_raw = live_price * (1.0 - tp_dist_ratio)
            sl_val = float(exchange.price_to_precision(symbol, sl_raw)) if not DRY_RUN else round(sl_raw, 6)
            tp_val = float(exchange.price_to_precision(symbol, tp_raw)) if not DRY_RUN else round(tp_raw, 6)

            if DRY_RUN:
                with state_lock:
                    dry_run_positions[symbol] = {
                        "side": "short",
                        "contracts": amount,
                        "entry_price": live_price,
                        "margin_used": required_margin,
                    }
                    active_position_meta[symbol] = {
                        "side": "short",
                        "entry_price": live_price,
                        "entry_bar_ts": signal_bar_ts,
                        "entry_time_sec": entry_now_sec,
                        "peak_price": live_price,
                        "trough_price": live_price,
                        "peak_pnl_usdc": 0.0,
                        "trailing_active": False,
                        "initial_sl_price": sl_val,
                        "last_synced_sl": sl_val,
                    }
                    last_trade_bar_ts[symbol] = signal_bar_ts
                    daily_trades += 1
                free_usdc = max(0.0, free_usdc - required_margin)
                used_margin_usdc += required_margin
                total_open_positions += 1
                msg = f"🧪 [DRY_RUN] ENTRÉE SHORT [{cfg.base_tf}/{cfg.htf_tf}] sur {symbol} @ {live_price}$ | Taille: {amount} (~{amount * live_price:.2f}$) | SL {sl_val}$ / TP {tp_val}$"
                save_daily_state()
                avg_px = live_price
                active_amt = amount
            else:
                ok, avg_px, active_amt, order_id, err = execute_entry_order(
                    symbol, "short", amount, live_price, dex_key, spot_mode
                )
                if not ok:
                    line = f"⏸️ Entrée SHORT abandonnée sur {symbol} ({err})"
                    analysis["status"] = "Entrée non remplie"
                    analysis["detail"] = line
                    log_event(line, is_trade=False)
                    return line, free_usdc, total_open_positions, used_margin_usdc, analysis

                sl_calc = compute_usdc_sl_price("short", avg_px, active_amt, MAX_LOSS_PER_TRADE_USDC) if MAX_LOSS_PER_TRADE_USDC > 0 else avg_px * (1.0 + sl_dist_ratio)
                sl_val = float(exchange.price_to_precision(symbol, sl_calc))
                tp_val = float(exchange.price_to_precision(symbol, avg_px * (1.0 - tp_dist_ratio)))

                prot_tags = place_protection_orders(symbol, "short", active_amt, sl_val, tp_val, spot_mode)
                prot_txt = f" | Protections: {', '.join(prot_tags)}" if prot_tags else ""

                with state_lock:
                    active_position_meta[symbol] = {
                        "side": "short",
                        "entry_price": avg_px,
                        "entry_bar_ts": signal_bar_ts,
                        "entry_time_sec": entry_now_sec,
                        "peak_price": max(avg_px, live_price),
                        "trough_price": min(avg_px, live_price),
                        "peak_pnl_usdc": 0.0,
                        "trailing_active": False,
                        "initial_sl_price": sl_val,
                        "last_synced_sl": sl_val,
                    }
                    last_trade_bar_ts[symbol] = signal_bar_ts
                    daily_trades += 1
                total_open_positions += 1
                free_usdc = max(0.0, free_usdc - required_margin)
                used_margin_usdc += required_margin
                save_daily_state()

                msg = (
                    f"⚡ ORDRE SHORT EXÉCUTÉ [{cfg.base_tf}/{cfg.htf_tf}] sur {symbol} @ {avg_px}$\n"
                    f"Taille: {active_amt} (~{active_amt * avg_px:.2f} USDC @ {eff_leverage}x) | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x\n"
                    f"SL: {sl_val}$ | TP: {tp_val}$ (-{tp_dist_ratio*100:.2f}%){prot_txt}"
                )

            exec_px = avg_px
            exec_amt = active_amt
            log_event(f"OUVERTURE SHORT [{cfg.base_tf}] {symbol} @ {exec_px}$ | Taille {exec_amt} (~{exec_amt * exec_px:.2f}$) | SL {sl_val}$ / TP {tp_val}$", is_trade=True)
            send_telegram_message(msg)

            try:
                envoyer_au_cerveau("SELL", symbol, f"Scalp SHORT @ {exec_px}$ ({eff_leverage}x)", free_usdc)
            except Exception as e:
                print(f"⚠️ Erreur d'envoi au cerveau (Short) : {e}", flush=True)

            analysis["status"] = "Trade SHORT ouvert"
            analysis["detail"] = msg
            return msg, free_usdc, total_open_positions, used_margin_usdc, analysis

        line = f"⚪ Veille {symbol} [{cfg.base_tf}] | Prix: {live_price}$ | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x | {setup_label} | {diag_summary}"
        analysis["status"] = "Veille (aucun trade)"
        analysis["detail"] = line
        return line, free_usdc, total_open_positions, used_margin_usdc, analysis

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

    mode_label = "DRY_RUN" if DRY_RUN else ("TESTNET" if USE_TESTNET else "LIVE")
    with state_lock:
        scan_phase = "Résolution symboles & leviers..."

    if ENABLE_GOLD:
        resolve_paxg_symbol()

    log_event(
        f"Démarrage du bot ({mode_label}) - levier {LEVERAGE}x / Maker={'ON' if USE_MAKER_ENTRY else 'OFF'} "
        f"| max {MAX_TOTAL_POSITIONS} trade(s) / {UNIFORM_NOTIONAL}$ / marge max {MAX_MARGIN_USAGE_PCT:.0f}%",
        is_trade=False,
    )

    try:
        with state_lock:
            initial_symbols = [s for s in cryptos if (PAIR_CONFIGS.get(s).enabled if PAIR_CONFIGS.get(s) else True)]
        for crypto in initial_symbols:
            cfg = PAIR_CONFIGS.get(crypto)
            lev = cfg.leverage if cfg else LEVERAGE
            set_initial_leverage(crypto, lev)
            time.sleep(1.0)

        _, initial_eq = get_free_and_total_usdc()
        with state_lock:
            if daily_start_equity is None:
                daily_start_equity = initial_eq
    except Exception as e:
        err_init = f"⚠️ Erreur initialisation bot_loop : {e}"
        print(err_init, flush=True)
        log_event(err_init, is_trade=False)

    while True:
        now_str = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
        with state_lock:
            last_scan_utc = now_str
            scan_phase = "Scan en cours..."

        today = pd.Timestamp.now("UTC").date()
        with state_lock:
            if today != current_day:
                current_day = today
                daily_trades = 0
                daily_losses = 0
                consecutive_losses = 0
                daily_realized_pnl_usdc = 0.0
                daily_start_equity = None

        if daily_start_equity is None:
            _, eq_now = get_free_and_total_usdc()
            with state_lock:
                daily_start_equity = eq_now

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

        equity_ref = total_eq if (total_eq and total_eq > 0) else (daily_start_equity or free_usdc)
        time.sleep(0.5)
        positions_snapshot = fetch_positions_snapshot()
        total_open_positions = len(positions_snapshot)
        used_margin_usdc = estimate_used_margin_usdc(positions_snapshot)
        stop_hit, stop_reason = is_daily_stop_hit()
        if stop_hit and CLOSE_POSITIONS_ON_DAILY_SL and positions_snapshot:
            for sym, p in list(positions_snapshot.items()):
                cfg_p = PAIR_CONFIGS.get(sym) or next(iter(PAIR_CONFIGS.values()))
                lev_p = 1 if is_spot_symbol(sym) else max(cfg_p.leverage, LEVERAGE, 1)
                px_p = get_current_price(sym, p.get("entry_price"), fetch_ticker_allowed=True)
                pnl_pct_p, pnl_usdc_p = compute_real_pnl_usdc(p, px_p, leverage=lev_p)
                close_position(sym, {**p, "pnl_pct": pnl_pct_p, "pnl_usdc": pnl_usdc_p}, stop_reason, px_p, pnl_pct_p, pnl_usdc_p, balance_hint=free_usdc)
            positions_snapshot = fetch_positions_snapshot()
            total_open_positions = len(positions_snapshot)
            used_margin_usdc = estimate_used_margin_usdc(positions_snapshot)

        now_str = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")

        with state_lock:
            last_scan_utc = now_str
            last_free_usdc = free_usdc
            losses_now = daily_losses
            trades_now = daily_trades
            pnl_day_now = daily_realized_pnl_usdc
            scan_symbols = list(cryptos)

        print(
            f"\n--- Scan Scalping [{mode_label}] | {now_str} | Solde libre: {free_usdc:.2f} USDC | "
            f"Marge: {used_margin_usdc:.2f} USDC | Pos: {total_open_positions}/{MAX_TOTAL_POSITIONS} | "
            f"Mise: {UNIFORM_NOTIONAL:.0f} | Levier: {LEVERAGE}x | Trades jour: {trades_now} | PnL net jour: {pnl_day_now:+.2f} USDC | "
            f"Pertes jour: {losses_now} ({stop_reason if stop_hit else 'sans blocage'}) ---",
            flush=True,
        )

        for crypto in scan_symbols:
            with state_lock:
                scan_phase = f"Analyse {crypto}..."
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
            trades_now=trades_done,
            pnl_day_now=pnl_done,
            losses_now=losses_done,
            pair_results=scan_pairs_payload,
        )

        save_daily_state()

        with state_lock:
            scan_phase = f"Pause {LOOP_INTERVAL}s..."
        time.sleep(LOOP_INTERVAL)


def start_bot_thread_once():
    global bot_thread_started
    if not RUN_BOT_LOOP:
        return
    with state_lock:
        if bot_thread_started:
            return
        bot_thread_started = True
    threading.Thread(target=bot_loop, daemon=True).start()


def is_authorized():
    if not DASHBOARD_TOKEN:
        return True
    token = request.args.get("token") or request.headers.get("X-Dashboard-Token", "")
    return token == DASHBOARD_TOKEN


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
      <div class="card"><div class="label">Mode blocage</div><div class="val" id="stopStatus">-</div></div>
    </div>

    <div class="panel">
      <h2>Trades pris / clôturés (historique récent)</h2>
      <div id="tradesList">Chargement...</div>
    </div>

    <div class="panel">
      <h2>Analyse technique par paire (Scalping multi-TF)</h2>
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

    const params = new URLSearchParams(window.location.search);
    const token = params.get('token') || '';
    const qs = token ? `token=${encodeURIComponent(token)}` : '';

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
      const bust = `${qs ? qs + '&' : '?'}_t=${Date.now()}`;
      try {
        const res = await fetch(`/status${bust}`, { cache: 'no-store' });
        if (!res.ok) {
          setSyncState(false, `Erreur HTTP ${res.status} sur /status (vérifier token)`);
          return;
        }
        const d = await res.json();
        const nowLocal = new Date().toLocaleTimeString('fr-FR');
        setSyncState(true, `Synchro web OK à ${nowLocal} | Phase : ${d.scan_phase || 'Actif'}`);

        document.getElementById('scanTime').textContent = `Dernier scan : ${d.last_scan_utc || 'en attente'} | Trades jour : ${d.daily_trades} | Max pos : ${d.max_total_positions} | Mise : ${d.uniform_notional} | Levier : ${d.leverage}x`;
        document.getElementById('freeUsdc').textContent = `${Number(d.free_usdc || 0).toFixed(2)} USDC`;

        const pnl = Number(d.daily_realized_pnl_usdc || 0);
        document.getElementById('pnlDay').textContent = `${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} USDC`;
        document.getElementById('losses').textContent = `${d.daily_losses}`;
        document.getElementById('stopStatus').textContent = d.daily_stop_active ? (d.daily_stop_reason || 'STOP ACTIF') : 'AUCUN BLOCAGE (24/24)';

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
    if not is_authorized():
        return "Accès refusé", 401
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/dashboard")
def dashboard():
    start_bot_thread_once()
    if not is_authorized():
        return "Accès refusé", 401
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/status")
def status():
    start_bot_thread_once()
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    stop_hit, stop_reason = is_daily_stop_hit()
    with state_lock:
        payload = {
            "pairs": list(cryptos),
            "leverage": LEVERAGE,
            "max_total_positions": MAX_TOTAL_POSITIONS,
            "uniform_notional": UNIFORM_NOTIONAL,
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
            "brain_url": BRAIN_URL,
            "brain_last_status": brain_last_status,
            "brain_last_error": brain_last_error,
            "brain_last_ok_utc": brain_last_ok_utc,
            "pairs_status": dict(last_pair_lines),
            "pairs_analysis": {k: dict(v) for k, v in last_pair_analysis.items()},
            "recent_trades": list(recent_trades),
            "recent_events": list(recent_events),
        }
    return jsonify(payload), 200, {"Cache-Control": "no-store"}


# --- INITIALISATION AU DÉMARRAGE ---
load_daily_state()
start_bot_thread_once()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
