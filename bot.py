import os
import threading
import time
from collections import deque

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

# --- PARAMÈTRES GLOBAUX STRATÉGIE ---
TIMEFRAME = "15m"
TIMEFRAME_HTF = "1h"
LOOP_INTERVAL = int(os.environ.get("LOOP_INTERVAL", "60"))
PAIR_SLEEP_SECONDS = float(os.environ.get("PAIR_SLEEP_SECONDS", "2.2"))
ORDER_SIZE_USDC = float(os.environ.get("ORDER_SIZE_USDC", "15.0"))
MIN_NOTIONAL_USDC = float(os.environ.get("MIN_NOTIONAL_USDC", "10.5"))
MARKET_SLIPPAGE = float(os.environ.get("MARKET_SLIPPAGE", "0.01"))
PLACE_EXCHANGE_SL_TP = os.environ.get("PLACE_EXCHANGE_SL_TP", "true").lower() == "true"
LEVERAGE = int(os.environ.get("LEVERAGE", "2"))
COOLDOWN_SECONDS = 180
MAX_POSITIONS_PER_SYMBOL = 1
MAX_TOTAL_POSITIONS = int(os.environ.get("MAX_TOTAL_POSITIONS", "0"))  # 0 = illimité (1 par paire)

# Paramètres EMA & RSI(7) de Wilder
EMA_FAST = 9
EMA_MEDIUM = 21
EMA_SLOW = 50
HTF_EMA_PERIOD = 50

RSI_PERIOD = 7
RSI_OVERSOLD = float(os.environ.get("RSI_OVERSOLD", "38.0"))
RSI_OVERBOUGHT = float(os.environ.get("RSI_OVERBOUGHT", "62.0"))
RSI_PULLBACK_LOOKBACK = 6
DEFAULT_PULLBACK_THRESHOLD = 0.015
REQUIRE_EMA_ALIGNMENT = os.environ.get("REQUIRE_EMA_ALIGNMENT", "true").lower() == "true"
REQUIRE_RSI_EXTREME = os.environ.get("REQUIRE_RSI_EXTREME", "false").lower() == "true"

# Paramètres ATR, Stops & Trailing (calibrés pour éviter les micro-pertes sur repli)
ATR_SL_MULT = 1.6
ATR_TP_MULT = 2.4
TRAILING_ATR_MULT = 1.25
TRAILING_ACTIVATION_ATR_MULT = 1.0
TRAILING_MIN_PROFIT_PCT = 0.0035  # +0.35% minimum avant d'activer le trailing
FEE_BREAKEVEN_PCT = 0.0015        # +0.15% plancher de breakeven net (couvre les frais aller-retour)
HTF_EXIT_MIN_PNL_PCT = 0.0030     # +0.30% minimum pour sortir sur retournement 1h
MIN_SL_PCT = 0.005
MIN_ATR_PCT = float(os.environ.get("MIN_ATR_PCT", "0.0010"))

VOL_SMA_PERIOD = 20
DEFAULT_MIN_VOL_MULT = float(os.environ.get("MIN_VOL_MULT", "0.85"))
SPOT_MIN_VOL_MULT = float(os.environ.get("SPOT_MIN_VOL_MULT", "0.80"))
DEFAULT_MIN_ADX = float(os.environ.get("MIN_ADX", "19.0"))

MAX_DAILY_LOSSES = 3
MAX_DAILY_LOSS_PCT = 2.0
CLOSE_POSITIONS_ON_DAILY_SL = True

NVDA_PLACEHOLDER = "NVDA/USDC:USDC"

# 10 paires majeures : stratégie conservée, paramètres adaptés à chaque paire
PAIR_CONFIG = {
    "BTC/USDC:USDC": {
        "min_vol": 0.85,
        "min_adx": 18.5,
        "pullback_pct": 0.012,
        "require_rsi_extreme": False,
    },
    "ETH/USDC:USDC": {
        "min_vol": 0.90,
        "min_adx": 19.5,
        "pullback_pct": 0.015,
        "require_rsi_extreme": False,
    },
    "SOL/USDC:USDC": {
        "min_vol": 1.00,
        "min_adx": 21.0,
        "pullback_pct": 0.016,
        "require_rsi_extreme": False,
    },
    NVDA_PLACEHOLDER: {
        "min_vol": 0.80,
        "min_adx": 18.0,
        "pullback_pct": 0.015,
        "require_rsi_extreme": False,
    },
    "HYPE/USDC:USDC": {
        "min_vol": 0.95,
        "min_adx": 20.0,
        "pullback_pct": 0.016,
        "require_rsi_extreme": False,
    },
    "SUI/USDC:USDC": {
        "min_vol": 0.95,
        "min_adx": 20.5,
        "pullback_pct": 0.017,
        "require_rsi_extreme": False,
    },
    "LINK/USDC:USDC": {
        "min_vol": 0.85,
        "min_adx": 19.0,
        "pullback_pct": 0.015,
        "require_rsi_extreme": False,
    },
    "AVAX/USDC:USDC": {
        "min_vol": 0.90,
        "min_adx": 19.5,
        "pullback_pct": 0.016,
        "require_rsi_extreme": False,
    },
    "XRP/USDC:USDC": {
        "min_vol": 0.90,
        "min_adx": 19.0,
        "pullback_pct": 0.015,
        "require_rsi_extreme": False,
    },
    "DOGE/USDC:USDC": {
        "min_vol": 1.00,
        "min_adx": 21.0,
        "pullback_pct": 0.018,
        "require_rsi_extreme": False,
    },
}

cryptos = list(PAIR_CONFIG.keys())

daily_losses = 0
daily_realized_pnl_usdc = 0.0
daily_start_equity = None
current_day = pd.Timestamp.now("UTC").date()
last_scan_utc = None
scan_phase = "Initialisation..."
last_free_usdc = 0.0
last_trade_ts = {sym: 0.0 for sym in cryptos}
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
        "ema200": None,
        "setup": "Aucun",
        "detail": "En attente...",
    }
    for sym in cryptos
}

position_highs = {}
position_lows = {}
dry_run_positions = {}

recent_events = deque(maxlen=40)
recent_trades = deque(maxlen=25)
state_lock = threading.Lock()
markets_loaded = False


# --- GESTION DES RATE LIMITS (429) ---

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


# --- ROUTES POUR L'APPLICATION (PWA) ---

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


def send_telegram_message(message):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
            requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=10)
        except Exception as e:
            print(f"Erreur Telegram: {e}", flush=True)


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
    # Ex: "XYZ-NVDA/USDC:USDC" -> préfixe DEX "xyz", "BTC/USDC:USDC" -> ""
    base = symbol.split("/")[0].upper()
    if "-" in base:
        return base.split("-", 1)[0].lower()
    return ""


def get_pair_settings(symbol, spot_mode):
    cfg = PAIR_CONFIG.get(symbol) or PAIR_CONFIG.get(NVDA_PLACEHOLDER) or {}
    default_vol = SPOT_MIN_VOL_MULT if spot_mode else DEFAULT_MIN_VOL_MULT
    return {
        "min_vol": float(cfg.get("min_vol", default_vol)),
        "min_adx": float(cfg.get("min_adx", DEFAULT_MIN_ADX)),
        "pullback_pct": float(cfg.get("pullback_pct", DEFAULT_PULLBACK_THRESHOLD)),
        "require_rsi_extreme": bool(cfg.get("require_rsi_extreme", REQUIRE_RSI_EXTREME)),
    }


def resolve_nvda_symbol():
    """Résout le symbole NVDA sur Hyperliquid (perp/spot/HIP-3) et migre la configuration associée."""
    try:
        ensure_markets_loaded()
        markets = exchange.markets or {}
        symbols = list(markets.keys())
        nvda_candidates = [s for s in symbols if "NVDA" in s.upper()]
        if not nvda_candidates:
            msg = "ℹ️ Aucun symbole contenant NVDA trouvé sur ce compte/réseau Hyperliquid."
            print(msg, flush=True)
            log_event(msg, is_trade=False)
            return None

        perp_candidates = [
            s for s in nvda_candidates
            if (markets.get(s) or {}).get("swap") is True or ":" in s
        ]
        perp_usdc = [s for s in perp_candidates if "USDC" in s.upper()]
        spot_usdc = [s for s in nvda_candidates if "USDC" in s.upper() and s not in perp_candidates]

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
            chosen = nvda_candidates[0]
            mode_txt = "SPOT" if is_spot_symbol(chosen) else "PERP"

        dex_key = _dex_key_for_symbol(chosen)
        dex_info = f" | DEX={dex_key}" if dex_key else ""

        with state_lock:
            base_cfg = PAIR_CONFIG.pop(NVDA_PLACEHOLDER, {
                "min_vol": 0.80,
                "min_adx": 18.0,
                "pullback_pct": 0.015,
                "require_rsi_extreme": False,
            })
            if chosen != NVDA_PLACEHOLDER:
                base_cfg["min_vol"] = max(float(base_cfg.get("min_vol", 0.80)), 0.80 if mode_txt == "PERP" else 0.75)
                PAIR_CONFIG[chosen] = base_cfg

            if NVDA_PLACEHOLDER in cryptos:
                idx = cryptos.index(NVDA_PLACEHOLDER)
                cryptos[idx] = chosen
            elif chosen not in cryptos:
                cryptos.append(chosen)

            last_trade_ts.setdefault(chosen, 0.0)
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
                    "ema200": None,
                    "setup": "Aucun",
                    "detail": "En attente...",
                },
            )
            if chosen != NVDA_PLACEHOLDER:
                last_trade_ts.pop(NVDA_PLACEHOLDER, None)
                last_pair_lines.pop(NVDA_PLACEHOLDER, None)
                last_pair_analysis.pop(NVDA_PLACEHOLDER, None)

        msg = f"📌 Symbole NVDA résolu sur Hyperliquid : {chosen} ({mode_txt}{dex_info}) | Profil synchronisé"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return chosen
    except Exception as e:
        msg = f"⚠️ Impossible de résoudre le symbole NVDA : {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return None


def get_free_and_total_usdc():
    if DRY_RUN:
        with state_lock:
            used_dry = sum(p.get("margin_used", 0.0) for p in dry_run_positions.values())
        free_dry = max(0.0, 500.0 - used_dry)
        return free_dry, 500.0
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
        msg = f"🧪 [DRY_RUN] Levier simulé à {leverage}x sur {symbol}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return True
    try:
        ensure_markets_loaded()
        if symbol not in exchange.markets:
            msg = f"⚠️ Marché {symbol} absent des marchés chargés : réglage levier ignoré"
            print(msg, flush=True)
            log_event(msg, is_trade=False)
            return False
        market = exchange.market(symbol)
        if market.get("spot") is True or ":" not in symbol:
            msg = f"ℹ️ Marché SPOT détecté sur {symbol} ({market.get('id', symbol)}) : levier non applicable (1x)"
            print(msg, flush=True)
            log_event(msg, is_trade=False)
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
    if not fetch_ticker_allowed or DRY_RUN:
        return float(fallback_price)
    try:
        ticker = call_with_429_retry(exchange.fetch_ticker, symbol, max_retries=2, base_delay=3.0)
        last_price = ticker.get("last") or ticker.get("close")
        if last_price is not None and float(last_price) > 0:
            return float(last_price)
    except Exception:
        pass
    return float(fallback_price)


def wilders_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def compute_indicators(df: pd.DataFrame, pullback_threshold: float) -> pd.DataFrame:
    df = df.copy()
    df["EMA_9"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["EMA_21"] = df["close"].ewm(span=EMA_MEDIUM, adjust=False).mean()
    df["EMA_50"] = df["close"].ewm(span=EMA_SLOW, adjust=False).mean()
    df["EMA_200"] = df["close"].ewm(span=200, adjust=False).mean()

    df["RSI_7"] = wilders_rsi(df["close"], RSI_PERIOD)
    df["RSI_14"] = wilders_rsi(df["close"], 14)

    df["RSI_WAS_OVERSOLD"] = (
        df["RSI_7"].rolling(RSI_PULLBACK_LOOKBACK).min() <= RSI_OVERSOLD
    ) & (df["RSI_7"] > RSI_OVERSOLD)

    df["RSI_WAS_OVERBOUGHT"] = (
        df["RSI_7"].rolling(RSI_PULLBACK_LOOKBACK).max() >= RSI_OVERBOUGHT
    ) & (df["RSI_7"] < RSI_OVERBOUGHT)

    df["DIST_TO_EMA21"] = (df["close"] - df["EMA_21"]) / df["EMA_21"].replace(0, np.nan)
    df["NEAR_EMA21"] = df["DIST_TO_EMA21"].abs() <= pullback_threshold

    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR_14"] = tr.ewm(alpha=1.0 / 14, adjust=False).mean()

    df["VOL_SMA"] = df["volume"].rolling(window=VOL_SMA_PERIOD).mean()

    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up > down) & (up > 0)] = up[(up > down) & (up > 0)]
    minus_dm[(down > up) & (down > 0)] = down[(down > up) & (down > 0)]

    atr_safe = df["ATR_14"].replace(0, np.nan)
    plus_di = 100.0 * (plus_dm.ewm(alpha=1.0 / 14, adjust=False).mean() / atr_safe)
    minus_di = 100.0 * (minus_dm.ewm(alpha=1.0 / 14, adjust=False).mean() / atr_safe)

    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = ((plus_di - minus_di).abs() / di_sum) * 100.0
    df["ADX_14"] = dx.ewm(alpha=1.0 / 14, adjust=False).mean().fillna(0.0)

    return df


def compute_real_pnl_usdc(pos, current_price):
    contracts = float(pos.get("contracts") or 0.0)
    entry = float(pos.get("entry_price") or 0.0)
    side = pos.get("side", "long")
    if contracts <= 0 or entry <= 0:
        return 0.0, 0.0

    exchange_upnl = pos.get("unrealized_pnl")
    if exchange_upnl is not None:
        pnl_usdc = float(exchange_upnl)
        notional = contracts * entry
        pnl_pct = (pnl_usdc / notional) if notional > 0 else 0.0
        return pnl_pct, pnl_usdc

    if side == "long":
        pnl_pct = (current_price - entry) / entry
        pnl_usdc = (current_price - entry) * contracts
    else:
        pnl_pct = (entry - current_price) / entry
        pnl_usdc = (entry - current_price) * contracts
    return pnl_pct, pnl_usdc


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


def fetch_positions_snapshot():
    """Récupère les positions ouvertes groupées par DEX (requis pour les marchés HIP-3)."""
    if DRY_RUN:
        with state_lock:
            return {sym: {**p} for sym, p in dry_run_positions.items()}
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
        return snap
    except Exception as e:
        msg = f"Erreur récupération positions (snapshot): {e}"
        print(msg, flush=True)
        log_event(msg, is_trade=False)
        return snap


def get_open_position(symbol, current_price=None, snapshot=None):
    if DRY_RUN:
        with state_lock:
            dry_pos = dry_run_positions.get(symbol)
            dry_copy = dict(dry_pos) if dry_pos else None
        if not dry_copy:
            return None
        px = float(current_price) if current_price else float(dry_copy["entry_price"])
        pnl_pct, pnl_usdc = compute_real_pnl_usdc(dry_copy, px)
        return {
            **dry_copy,
            "pnl_pct": pnl_pct,
            "pnl_usdc": pnl_usdc,
        }

    if is_spot_symbol(symbol):
        return None

    if snapshot is not None:
        base_pos = snapshot.get(symbol)
        if not base_pos:
            return None
        px = float(current_price) if current_price else float(base_pos["entry_price"])
        pnl_pct, pnl_usdc = compute_real_pnl_usdc(base_pos, px)
        return {
            **base_pos,
            "pnl_pct": pnl_pct,
            "pnl_usdc": pnl_usdc,
        }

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
                pnl_pct, pnl_usdc = compute_real_pnl_usdc(parsed, px)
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
    """Place les ordres déclencheurs SL et TP côté exchange après ouverture d'une position."""
    if DRY_RUN or spot_mode or not PLACE_EXCHANGE_SL_TP:
        return []
    placed = []
    close_side = "sell" if side == "long" else "buy"
    dex_key = _dex_key_for_symbol(symbol)
    base_params = {"reduceOnly": True}
    if dex_key:
        base_params["dex"] = dex_key

    sl_attempts = [
        ("stopLoss", "market", close_side, amount, None, {**base_params, "stopLossPrice": sl_price, "triggerPrice": sl_price}),
        ("stopLoss", "market", close_side, amount, sl_price, {**base_params, "triggerPrice": sl_price, "stopPrice": sl_price}),
    ]
    sl_ok = False
    for otype, omode, oside, oamt, opx, oparams in sl_attempts:
        try:
            resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
            if resp and (resp.get("id") or resp.get("info")):
                placed.append(f"SL@{sl_price}")
                sl_ok = True
                break
        except Exception:
            continue
    if not sl_ok:
        log_event(f"⚠️ Ordre SL exchange non placé sur {symbol} (surveillance logicielle active)", is_trade=False)

    tp_attempts = [
        ("takeProfit", "market", close_side, amount, None, {**base_params, "takeProfitPrice": tp_price, "triggerPrice": tp_price}),
        ("takeProfit", "market", close_side, amount, tp_price, {**base_params, "triggerPrice": tp_price}),
    ]
    tp_ok = False
    for otype, omode, oside, oamt, opx, oparams in tp_attempts:
        try:
            resp = call_with_429_retry(exchange.create_order, symbol, otype, oside, oamt, opx, params=oparams, max_retries=1, base_delay=2.0)
            if resp and (resp.get("id") or resp.get("info")):
                placed.append(f"TP@{tp_price}")
                tp_ok = True
                break
        except Exception:
            continue
    if not tp_ok:
        log_event(f"⚠️ Ordre TP exchange non placé sur {symbol} (surveillance logicielle active)", is_trade=False)

    return placed


def close_position(symbol, pos, reason, price, pnl_pct, real_pnl_usdc):
    global daily_losses, daily_realized_pnl_usdc

    side = pos["side"]
    contracts = float(pos["contracts"])
    spot_mode = is_spot_symbol(symbol)

    try:
        if DRY_RUN:
            with state_lock:
                dry_run_positions.pop(symbol, None)
        else:
            cancel_open_orders_for_symbol(symbol)
            dex_key = _dex_key_for_symbol(symbol)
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

        direction_label = "LONG" if side == "long" else "SHORT"
        with state_lock:
            position_highs.pop(symbol, None)
            position_lows.pop(symbol, None)
            daily_realized_pnl_usdc += real_pnl_usdc
            if real_pnl_usdc < 0:
                daily_losses += 1
            last_trade_ts[symbol] = time.time()
            losses_now = daily_losses
            pnl_day_now = daily_realized_pnl_usdc

        prefix = "🧪 [DRY_RUN] " if DRY_RUN else ""
        msg = (
            f"{prefix}🔒 CLÔTURE {direction_label} ({reason}) sur {symbol}\n"
            f"Taille: {contracts} | Prix estimé: {price}$ | PnL réel: {pnl_pct * 100:+.2f}% ({real_pnl_usdc:+.4f} USDC)\n"
            f"PnL jour: {pnl_day_now:+.2f} USDC | Pertes: {losses_now}/{MAX_DAILY_LOSSES}"
        )
        print(msg, flush=True)
        log_event(
            f"{prefix}FERMETURE {direction_label} ({reason}) {symbol} @ {price}$ | PnL: {pnl_pct*100:+.2f}% ({real_pnl_usdc:+.4f} USDC)",
            is_trade=True,
        )
        send_telegram_message(msg)
        return f"🔒 Position {direction_label} clôturée ({reason}) sur {symbol}"

    except Exception as e:
        error_msg = f"🚨 ÉCHEC CRITIQUE DE CLÔTURE sur {symbol} ({side}) : {e}. VÉRIFIEZ MANUELLEMENT SUR HYPERLIQUID !"
        print(error_msg, flush=True)
        log_event(error_msg, is_trade=True)
        send_telegram_message(error_msg)
        return error_msg


def is_daily_stop_hit():
    with state_lock:
        losses_now = daily_losses
        pnl_day_now = daily_realized_pnl_usdc
        start_eq = daily_start_equity

    if losses_now >= MAX_DAILY_LOSSES:
        return True, f"Limite de {MAX_DAILY_LOSSES} pertes atteinte"

    if start_eq and start_eq > 0:
        loss_pct = (-pnl_day_now / start_eq) * 100
        if loss_pct >= MAX_DAILY_LOSS_PCT:
            return True, f"Stop-loss journalier atteint (-{loss_pct:.2f}% / -{MAX_DAILY_LOSS_PCT}%)"

    return False, ""


def compute_order_size_and_margin(symbol, live_price, free_usdc, eff_leverage, spot_mode):
    """Calcule une taille d'ordre valide respectant la précision exchange, le notionnel minimum et la marge dispo."""
    target_notional = max(ORDER_SIZE_USDC, MIN_NOTIONAL_USDC)
    max_affordable_notional = free_usdc * eff_leverage * 0.98
    if max_affordable_notional < MIN_NOTIONAL_USDC:
        return 0.0, 0.0, f"Marge insuffisante pour notionnel min ({max_affordable_notional:.2f} < {MIN_NOTIONAL_USDC:.2f} USDC)"

    effective_notional = min(target_notional, max_affordable_notional)
    raw_amount = effective_notional / live_price

    if DRY_RUN:
        amount = round(raw_amount, 6)
    else:
        amount = float(exchange.amount_to_precision(symbol, raw_amount))

    if amount <= 0:
        return 0.0, 0.0, f"Quantité arrondie à 0 ({raw_amount:.8f}) sur {symbol}"

    actual_notional = amount * live_price
    if actual_notional < MIN_NOTIONAL_USDC * 0.98:
        return 0.0, 0.0, f"Notionnel trop faible ({actual_notional:.2f} < {MIN_NOTIONAL_USDC:.2f} USDC)"

    required_margin = 0.0 if spot_mode else (actual_notional / max(eff_leverage, 1))
    if free_usdc < required_margin:
        return 0.0, 0.0, f"Solde libre insuffisant ({free_usdc:.2f} < {required_margin:.2f} USDC)"

    return amount, required_margin, ""


def check_signal(symbol, free_usdc, daily_stop_active=False, total_open_positions=0, positions_snapshot=None):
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
        "ema200": None,
        "setup": "Aucun",
        "detail": "",
    }
    try:
        ensure_markets_loaded()
        if not DRY_RUN and symbol not in exchange.markets:
            line = f"⚠️ Marché {symbol} absent sur Hyperliquid"
            analysis["status"] = "Marché absent"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        spot_mode = is_spot_symbol(symbol)
        eff_leverage = 1 if spot_mode else max(LEVERAGE, 1)
        pair_cfg = get_pair_settings(symbol, spot_mode)
        min_vol_req = pair_cfg["min_vol"]
        min_adx_req = pair_cfg["min_adx"]
        pullback_req = pair_cfg["pullback_pct"]
        req_rsi_ext = pair_cfg["require_rsi_extreme"]

        ohlcv = call_with_429_retry(exchange.fetch_ohlcv, symbol, timeframe=TIMEFRAME, limit=250)
        if not ohlcv or len(ohlcv) < 200:
            line = f"❌ Pas assez de données pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, analysis

        df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df = compute_indicators(df, pullback_req)

        time.sleep(0.4)
        ohlcv_htf = call_with_429_retry(exchange.fetch_ohlcv, symbol, timeframe=TIMEFRAME_HTF, limit=HTF_EMA_PERIOD + 20)
        if not ohlcv_htf or len(ohlcv_htf) < 3:
            line = f"❌ Pas assez de données HTF pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, analysis

        df_htf = pd.DataFrame(ohlcv_htf, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df_htf["HTF_EMA"] = df_htf["close"].ewm(span=HTF_EMA_PERIOD, adjust=False).mean()

        closed_htf = df_htf.iloc[-2]
        htf_close = float(closed_htf["close"])
        htf_ema = float(closed_htf["HTF_EMA"])
        htf_trend_up = htf_close > htf_ema
        htf_trend_down = htf_close < htf_ema

        closed = df.iloc[-2]
        forming_close = float(df.iloc[-1]["close"])

        closed_price = float(closed["close"])
        with state_lock:
            has_dry_pos = symbol in dry_run_positions
        has_open_pos = bool((positions_snapshot or {}).get(symbol)) or has_dry_pos
        live_price = get_current_price(symbol, forming_close, fetch_ticker_allowed=has_open_pos)
        atr = float(closed["ATR_14"])
        rsi7 = float(closed["RSI_7"])
        vol = float(closed["volume"])
        vol_sma = float(closed["VOL_SMA"]) if pd.notna(closed["VOL_SMA"]) else 0.0
        adx = float(closed["ADX_14"]) if pd.notna(closed["ADX_14"]) else 0.0
        ema9 = float(closed["EMA_9"])
        ema21 = float(closed["EMA_21"])
        ema50 = float(closed["EMA_50"])
        ema200 = float(closed["EMA_200"])

        if atr <= 0 or closed_price <= 0 or live_price <= 0:
            line = f"⚠️ Données ATR ou prix invalides pour {symbol}"
            analysis["detail"] = line
            log_event(line, is_trade=False)
            return line, free_usdc, total_open_positions, analysis

        atr_ratio = atr / closed_price
        vol_ratio = (vol / vol_sma) if vol_sma > 0 else 0.0

        analysis.update({
            "price": round(live_price, 4),
            "rsi": round(rsi7, 1),
            "vol_ratio": round(vol_ratio, 2),
            "atr_pct": round(atr_ratio * 100, 2),
            "adx": round(adx, 1),
            "ema9": round(ema9, 4),
            "ema21": round(ema21, 4),
            "ema50": round(ema50, 4),
            "ema200": round(ema200, 4),
        })

        sl_dist_ratio = max(ATR_SL_MULT * atr_ratio, MIN_SL_PCT)
        tp_dist_ratio = max(ATR_TP_MULT * atr_ratio, sl_dist_ratio * 1.4)

        pos = get_open_position(symbol, current_price=live_price, snapshot=positions_snapshot)

        # --- GESTION D'UNE POSITION OUVERTE SUR CETTE PAIRE ---
        if pos:
            entry = float(pos["entry_price"])
            side = pos["side"]
            pnl_pct = float(pos["pnl_pct"])
            real_pnl_usdc = float(pos["pnl_usdc"])

            analysis["status"] = f"Position {side.upper()}"
            analysis["setup"] = f"Entrée {entry}$ | PnL {pnl_pct*100:+.2f}% ({real_pnl_usdc:+.2f}$)"

            if daily_stop_active and CLOSE_POSITIONS_ON_DAILY_SL:
                line = close_position(symbol, pos, "Stop-Loss Journalier", live_price, pnl_pct, real_pnl_usdc)
                analysis["status"] = "Clôturée"
                analysis["detail"] = line
                return line, free_usdc, max(0, total_open_positions - 1), analysis

            if side == "long":
                with state_lock:
                    current_high = position_highs.get(symbol, entry)
                    new_high = max(current_high, live_price)
                    position_highs[symbol] = new_high

                tp_price = entry * (1 + tp_dist_ratio)
                sl_price = entry * (1 - sl_dist_ratio)
                sl_label = "SL Initial"

                activation_price = max(
                    entry + (TRAILING_ACTIVATION_ATR_MULT * atr),
                    entry * (1 + TRAILING_MIN_PROFIT_PCT),
                )
                if new_high >= activation_price:
                    be_floor = entry * (1 + FEE_BREAKEVEN_PCT)
                    trailing_sl = max(new_high - (TRAILING_ATR_MULT * atr), be_floor)
                    if trailing_sl > sl_price:
                        sl_price = trailing_sl
                        sl_label = f"Trailing SL ({TRAILING_ATR_MULT}x ATR | BE+)"

                if live_price >= tp_price:
                    line = close_position(symbol, pos, "Take-Profit ATR", live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = "Clôturée (TP)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                if live_price <= sl_price:
                    line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = f"Clôturée ({sl_label})"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                if (not htf_trend_up) and pnl_pct >= HTF_EXIT_MIN_PNL_PCT:
                    line = close_position(symbol, pos, "Retournement 1h", live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = "Clôturée (Tendance 1h)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                line = (
                    f"🟢 LONG {symbol} | Taille: {pos['contracts']} | Entrée: {entry}$ | Actuel: {live_price}$ | "
                    f"PnL: {pnl_pct*100:+.2f}% ({real_pnl_usdc:+.2f}$) | {sl_label} @ {sl_price:.4f}$"
                )
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, analysis

            else:  # SHORT
                with state_lock:
                    current_low = position_lows.get(symbol, entry)
                    new_low = min(current_low, live_price)
                    position_lows[symbol] = new_low

                tp_price = entry * (1 - tp_dist_ratio)
                sl_price = entry * (1 + sl_dist_ratio)
                sl_label = "SL Initial"

                activation_price = min(
                    entry - (TRAILING_ACTIVATION_ATR_MULT * atr),
                    entry * (1 - TRAILING_MIN_PROFIT_PCT),
                )
                if new_low <= activation_price:
                    be_ceiling = entry * (1 - FEE_BREAKEVEN_PCT)
                    trailing_sl = min(new_low + (TRAILING_ATR_MULT * atr), be_ceiling)
                    if trailing_sl < sl_price:
                        sl_price = trailing_sl
                        sl_label = f"Trailing SL ({TRAILING_ATR_MULT}x ATR | BE+)"

                if live_price <= tp_price:
                    line = close_position(symbol, pos, "Take-Profit ATR", live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = "Clôturée (TP)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                if live_price >= sl_price:
                    line = close_position(symbol, pos, sl_label, live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = f"Clôturée ({sl_label})"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                if (not htf_trend_down) and pnl_pct >= HTF_EXIT_MIN_PNL_PCT:
                    line = close_position(symbol, pos, "Retournement 1h", live_price, pnl_pct, real_pnl_usdc)
                    analysis["status"] = "Clôturée (Tendance 1h)"
                    analysis["detail"] = line
                    return line, free_usdc, max(0, total_open_positions - 1), analysis

                line = (
                    f"🔻 SHORT {symbol} | Taille: {pos['contracts']} | Entrée: {entry}$ | Actuel: {live_price}$ | "
                    f"PnL: {pnl_pct*100:+.2f}% ({real_pnl_usdc:+.2f}$) | {sl_label} @ {sl_price:.4f}$"
                )
                analysis["detail"] = line
                return line, free_usdc, total_open_positions, analysis

        # --- ÉVALUATION DU SETUP TECHNIQUE (SPÉCIFIQUE À LA PAIRE) ---
        ema_align_long = ((ema9 > ema21) and (ema21 > ema50)) if REQUIRE_EMA_ALIGNMENT else (ema9 > ema21)
        ema_align_short = ((ema9 < ema21) and (ema21 < ema50)) if REQUIRE_EMA_ALIGNMENT else (ema9 < ema21)

        rsi_long_ok = bool(closed["RSI_WAS_OVERSOLD"]) if req_rsi_ext else (rsi7 < 65.0)
        rsi_short_ok = bool(closed["RSI_WAS_OVERBOUGHT"]) if req_rsi_ext else (rsi7 > 35.0)

        long_setup = (
            htf_trend_up
            and ema_align_long
            and bool(closed["NEAR_EMA21"])
            and (closed_price > ema21)
            and rsi_long_ok
        )

        short_setup = (
            (not spot_mode)
            and htf_trend_down
            and ema_align_short
            and bool(closed["NEAR_EMA21"])
            and (closed_price < ema21)
            and rsi_short_ok
        )

        if long_setup:
            setup_label = "Pullback LONG (15m + 1h)"
        elif short_setup:
            setup_label = "Pullback SHORT (15m + 1h)"
        else:
            htf_dir = "1h HAUSSE" if htf_trend_up else "1h BAISSE"
            ema_dir = "EMA OK" if (ema_align_long or ema_align_short) else "EMA non alignées"
            near_str = "Proche EMA21" if bool(closed["NEAR_EMA21"]) else "Loin EMA21"
            setup_label = f"Aucun ({htf_dir} | {ema_dir} | {near_str})"

        analysis["setup"] = setup_label

        # --- FILTRES DE SÉCURITÉ & MARCHÉ ---
        if MAX_POSITIONS_PER_SYMBOL <= 0:
            line = f"🛑 Positions désactivées sur {symbol}"
            analysis["status"] = "Désactivé"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if MAX_TOTAL_POSITIONS > 0 and total_open_positions >= MAX_TOTAL_POSITIONS:
            line = f"🛑 Plafond global de {MAX_TOTAL_POSITIONS} positions atteint sur {symbol}."
            analysis["status"] = "Plafond global"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if daily_stop_active:
            line = f"⛔ Stop-loss journalier actif : pas de nouvelle entrée sur {symbol}"
            analysis["status"] = "Bloqué (Stop jour)"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        with state_lock:
            last_ts = last_trade_ts.get(symbol, 0.0)
        elapsed_since_trade = time.time() - last_ts
        if elapsed_since_trade < COOLDOWN_SECONDS:
            rem = int(COOLDOWN_SECONDS - elapsed_since_trade)
            line = f"⏳ Cooldown ({rem}s restantes) sur {symbol} | Setup: {setup_label}"
            analysis["status"] = f"Cooldown ({rem}s)"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if adx < min_adx_req:
            line = f"😴 Tendance trop faible (ADX: {adx:.1f} < {min_adx_req}) sur {symbol} | Setup: {setup_label}"
            analysis["status"] = "ADX insuffisant"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if atr_ratio < MIN_ATR_PCT:
            line = f"😴 Volatilité trop faible ({atr_ratio*100:.2f}% < {MIN_ATR_PCT*100:.2f}%) sur {symbol} | Setup: {setup_label}"
            analysis["status"] = "Volatilité faible"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if min_vol_req > 0 and (vol_sma <= 0 or vol_ratio < min_vol_req):
            line = f"🔇 Volume insuffisant ({vol_ratio:.2f}x < {min_vol_req}x) sur {symbol} | Setup: {setup_label}"
            analysis["status"] = "Volume faible"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        if not (long_setup or short_setup):
            line = f"⚪ Veille {symbol} | Prix: {live_price}$ | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x | {setup_label}"
            analysis["status"] = "Veille (aucun trade)"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        # Récupération d'un prix frais uniquement lorsqu'un setup valide est prêt
        live_price = get_current_price(symbol, forming_close, fetch_ticker_allowed=True)
        analysis["price"] = round(live_price, 4)

        amount, required_margin, size_err = compute_order_size_and_margin(
            symbol, live_price, free_usdc, eff_leverage, spot_mode
        )
        if amount <= 0:
            line = f"⚠️ Taille/marge non valide pour {symbol} ({size_err})"
            analysis["status"] = "Taille/marge invalide"
            analysis["detail"] = line
            return line, free_usdc, total_open_positions, analysis

        dex_key = _dex_key_for_symbol(symbol)

        if long_setup:
            sl_raw = live_price * (1 - sl_dist_ratio)
            tp_raw = live_price * (1 + tp_dist_ratio)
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
                    position_highs[symbol] = live_price
                    last_trade_ts[symbol] = time.time()
                free_usdc = max(0.0, free_usdc - required_margin)
                if not spot_mode:
                    total_open_positions += 1
                msg = f"🧪 [DRY_RUN] ENTRÉE LONG sur {symbol} @ {live_price}$ | Taille: {amount} | SL {sl_val}$ / TP {tp_val}$"
            else:
                params = {"slippage": MARKET_SLIPPAGE} if spot_mode else {"slippage": MARKET_SLIPPAGE}
                if dex_key:
                    params["dex"] = dex_key
                order_resp = call_with_429_retry(exchange.create_order, symbol, "market", "buy", amount, live_price, params=params)
                if not order_resp or (not order_resp.get("id") and not order_resp.get("info")):
                    line = f"⚠️ Ordre LONG non confirmé sur {symbol}"
                    analysis["status"] = "Ordre non confirmé"
                    analysis["detail"] = line
                    return line, free_usdc, total_open_positions, analysis

                avg_px = float(order_resp.get("average") or order_resp.get("price") or live_price)
                filled_amt = float(order_resp.get("filled") or 0.0)
                active_amt = filled_amt if filled_amt > 0 else amount
                prot_tags = place_protection_orders(symbol, "long", active_amt, sl_val, tp_val, spot_mode)
                prot_txt = f" | Protections: {', '.join(prot_tags)}" if prot_tags else ""

                with state_lock:
                    position_highs[symbol] = avg_px
                    last_trade_ts[symbol] = time.time()
                if not spot_mode and filled_amt > 0:
                    total_open_positions += 1
                    free_usdc = max(0.0, free_usdc - required_margin)

                msg = (
                    f"⚡ ORDRE LONG EXÉCUTÉ (Pullback 15m/1h) sur {symbol} @ {avg_px}$\n"
                    f"Taille: {active_amt} (~{active_amt * avg_px:.2f} USDC @ {eff_leverage}x) | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x\n"
                    f"SL: {sl_val}$ (-{sl_dist_ratio*100:.2f}%) | TP: {tp_val}$ (+{tp_dist_ratio*100:.2f}%){prot_txt}"
                )

            log_event(f"OUVERTURE LONG (Market) {symbol} @ {live_price}$ | Taille {amount} | SL {sl_val}$ / TP {tp_val}$", is_trade=True)
            send_telegram_message(msg)
            analysis["status"] = "Trade LONG ouvert"
            analysis["detail"] = msg
            return msg, free_usdc, total_open_positions, analysis

        if short_setup:
            sl_raw = live_price * (1 + sl_dist_ratio)
            tp_raw = live_price * (1 - tp_dist_ratio)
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
                    position_lows[symbol] = live_price
                    last_trade_ts[symbol] = time.time()
                free_usdc = max(0.0, free_usdc - required_margin)
                total_open_positions += 1
                msg = f"🧪 [DRY_RUN] ENTRÉE SHORT sur {symbol} @ {live_price}$ | Taille: {amount} | SL {sl_val}$ / TP {tp_val}$"
            else:
                params = {"slippage": MARKET_SLIPPAGE}
                if dex_key:
                    params["dex"] = dex_key
                order_resp = call_with_429_retry(exchange.create_order, symbol, "market", "sell", amount, live_price, params=params)
                if not order_resp or (not order_resp.get("id") and not order_resp.get("info")):
                    line = f"⚠️ Ordre SHORT non confirmé sur {symbol}"
                    analysis["status"] = "Ordre non confirmé"
                    analysis["detail"] = line
                    return line, free_usdc, total_open_positions, analysis

                avg_px = float(order_resp.get("average") or order_resp.get("price") or live_price)
                filled_amt = float(order_resp.get("filled") or 0.0)
                active_amt = filled_amt if filled_amt > 0 else amount
                prot_tags = place_protection_orders(symbol, "short", active_amt, sl_val, tp_val, spot_mode)
                prot_txt = f" | Protections: {', '.join(prot_tags)}" if prot_tags else ""

                with state_lock:
                    position_lows[symbol] = avg_px
                    last_trade_ts[symbol] = time.time()
                if filled_amt > 0:
                    total_open_positions += 1
                    free_usdc = max(0.0, free_usdc - required_margin)

                msg = (
                    f"⚡ ORDRE SHORT EXÉCUTÉ (Pullback 15m/1h) sur {symbol} @ {avg_px}$\n"
                    f"Taille: {active_amt} (~{active_amt * avg_px:.2f} USDC @ {eff_leverage}x) | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x\n"
                    f"SL: {sl_val}$ (+{sl_dist_ratio*100:.2f}%) | TP: {tp_val}$ (-{tp_dist_ratio*100:.2f}%){prot_txt}"
                )

            log_event(f"OUVERTURE SHORT (Market) {symbol} @ {live_price}$ | Taille {amount} | SL {sl_val}$ / TP {tp_val}$", is_trade=True)
            send_telegram_message(msg)
            analysis["status"] = "Trade SHORT ouvert"
            analysis["detail"] = msg
            return msg, free_usdc, total_open_positions, analysis

        line = f"⚪ Veille {symbol} | Prix: {live_price}$ | RSI7: {rsi7:.1f} | ADX: {adx:.1f} | Vol: {vol_ratio:.2f}x | {setup_label}"
        analysis["status"] = "Veille (aucun trade)"
        analysis["detail"] = line
        return line, free_usdc, total_open_positions, analysis

    except Exception as e:
        line = f"❌ Erreur sur {symbol}: {e}"
        analysis["detail"] = line
        print(line, flush=True)
        log_event(line, is_trade=False)
        if is_429_error(e):
            time.sleep(8.0)
        return line, free_usdc, total_open_positions, analysis


def bot_loop():
    global daily_losses, daily_realized_pnl_usdc, daily_start_equity, current_day, last_scan_utc, scan_phase, last_free_usdc

    mode_label = "DRY_RUN" if DRY_RUN else ("TESTNET" if USE_TESTNET else "LIVE")
    with state_lock:
        scan_phase = "Résolution symboles & leviers..."
    log_event(f"Démarrage du bot ({mode_label}) sur {TIMEFRAME}/{TIMEFRAME_HTF} (10 paires, multi-DEX & BE+)", is_trade=False)

    resolve_nvda_symbol()

    with state_lock:
        initial_symbols = list(cryptos)
    for crypto in initial_symbols:
        set_initial_leverage(crypto, LEVERAGE)
        time.sleep(1.2)

    _, initial_eq = get_free_and_total_usdc()
    with state_lock:
        daily_start_equity = initial_eq

    while True:
        now_str = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
        with state_lock:
            last_scan_utc = now_str
            scan_phase = "Scan en cours..."

        today = pd.Timestamp.now("UTC").date()
        with state_lock:
            if today != current_day:
                current_day = today
                daily_losses = 0
                daily_realized_pnl_usdc = 0.0
                daily_start_equity = None

        if daily_start_equity is None:
            _, eq_now = get_free_and_total_usdc()
            with state_lock:
                daily_start_equity = eq_now

        free_usdc, _ = get_free_and_total_usdc()
        time.sleep(0.6)
        positions_snapshot = fetch_positions_snapshot()
        total_open_positions = len(positions_snapshot)
        stop_hit, stop_reason = is_daily_stop_hit()
        now_str = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")

        with state_lock:
            last_scan_utc = now_str
            last_free_usdc = free_usdc
            losses_now = daily_losses
            pnl_day_now = daily_realized_pnl_usdc
            scan_symbols = list(cryptos)

        print(
            f"\n--- Scan Scalping ({TIMEFRAME}/{TIMEFRAME_HTF}) [{mode_label}] | {now_str} | Solde libre: {free_usdc:.2f} USDC | "
            f"Positions ouvertes: {total_open_positions} | PnL jour: {pnl_day_now:+.2f} USDC | Pertes: {losses_now}/{MAX_DAILY_LOSSES} | "
            f"Stop jour: {'OUI (' + stop_reason + ')' if stop_hit else 'NON'} ---",
            flush=True,
        )

        for crypto in scan_symbols:
            with state_lock:
                scan_phase = f"Analyse {crypto}..."
            line, free_usdc, total_open_positions, analysis = check_signal(
                crypto,
                free_usdc=free_usdc,
                daily_stop_active=stop_hit,
                total_open_positions=total_open_positions,
                positions_snapshot=positions_snapshot,
            )
            print(line, flush=True)
            with state_lock:
                last_scan_utc = pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC")
                last_pair_lines[crypto] = line
                last_pair_analysis[crypto] = analysis
                last_free_usdc = free_usdc
            time.sleep(PAIR_SLEEP_SECONDS)

        with state_lock:
            scan_phase = f"Pause {LOOP_INTERVAL}s..."
        time.sleep(LOOP_INTERVAL)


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
      <div class="card"><div class="label">PnL jour</div><div class="val" id="pnlDay">-</div></div>
      <div class="card"><div class="label">Pertes jour</div><div class="val" id="losses">-</div></div>
      <div class="card"><div class="label">Stop jour</div><div class="val" id="stopStatus">-</div></div>
    </div>

    <div class="panel">
      <h2>Trades pris / clôturés (historique récent)</h2>
      <div id="tradesList">Chargement...</div>
    </div>

    <div class="panel">
      <h2>Analyse technique par paire (15m + Filtre 1h)</h2>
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

    function fmt(v, suffix = '') {
      return (v === null || v === undefined) ? '-' : `${v}${suffix}`;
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

        document.getElementById('scanTime').textContent = `Dernier scan : ${d.last_scan_utc || 'en attente'} | TF : ${d.timeframe} | Mise : ${d.order_size_usdc} USDC @ ${d.leverage}x`;
        document.getElementById('freeUsdc').textContent = `${Number(d.free_usdc || 0).toFixed(2)} USDC`;

        const pnl = Number(d.daily_realized_pnl_usdc || 0);
        document.getElementById('pnlDay').textContent = `${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} USDC`;
        document.getElementById('losses').textContent = `${d.daily_losses}/${d.max_daily_losses}`;
        document.getElementById('stopStatus').textContent = d.daily_stop_active ? `ACTIF (${d.daily_stop_reason})` : 'NON';

        const trades = d.recent_trades || [];
        document.getElementById('tradesList').innerHTML = trades.length
          ? trades.map(t => `<div class="row">${t}</div>`).join('')
          : '<div class="row muted">Aucun trade pris ou clôturé pour le moment.</div>';

        const analysisMap = d.pairs_analysis || {};
        const pairsHtml = Object.values(analysisMap).map(a => `
          <div class="pair-card">
            <div class="pair-head">
              <span>${a.symbol} — ${fmt(a.price, '$')}</span>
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
          ? events.map(ev => `<div class="row">${ev}</div>`).join('')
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
    if not is_authorized():
        return "Accès refusé", 401
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/dashboard")
def dashboard():
    if not is_authorized():
        return "Accès refusé", 401
    return Response(render_template_string(DASHBOARD_HTML), mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/status")
def status():
    if not is_authorized():
        return jsonify({"error": "unauthorized"}), 401
    stop_hit, stop_reason = is_daily_stop_hit()
    with state_lock:
        payload = {
            "pairs": list(cryptos),
            "timeframe": TIMEFRAME,
            "leverage": LEVERAGE,
            "order_size_usdc": ORDER_SIZE_USDC,
            "free_usdc": round(last_free_usdc, 2),
            "last_scan_utc": last_scan_utc,
            "scan_phase": scan_phase,
            "daily_losses": daily_losses,
            "max_daily_losses": MAX_DAILY_LOSSES,
            "daily_realized_pnl_usdc": round(daily_realized_pnl_usdc, 4),
            "daily_start_equity": daily_start_equity,
            "daily_stop_active": stop_hit,
            "daily_stop_reason": stop_reason,
            "pairs_status": dict(last_pair_lines),
            "pairs_analysis": {k: dict(v) for k, v in last_pair_analysis.items()},
            "recent_trades": list(recent_trades),
            "recent_events": list(recent_events),
        }
    return jsonify(payload), 200, {"Cache-Control": "no-store"}


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
