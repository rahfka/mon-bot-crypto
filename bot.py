import ccxt
import pandas as pd
import time
import os
import threading
import requests
from flask import Flask

app = Flask(__name__)

HL_PRIVATE_KEY = os.environ.get("HYPERLIQUID_PRIVATE_KEY")
HL_WALLET_ADDRESS = os.environ.get("HYPERLIQUID_WALLET_ADDRESS")

exchange = ccxt.hyperliquid({
    'privateKey': HL_PRIVATE_KEY,
    'walletAddress': HL_WALLET_ADDRESS,
    'enableRateLimit': True,
    'timeout': 30000,
})

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# --- PARAMÈTRES SCALPING & RISQUE ---
TIMEFRAME = '5m'
LOOP_INTERVAL = 45            # Secondes entre deux cycles d'analyse
ORDER_SIZE_USDC = 15.0        # Taille nominale par trade en USDC
LEVERAGE = 3                  # Levier cible appliqué au démarrage

ATR_SL_MULT = 1.2             # Stop-Loss initial = 1.2 x ATR
ATR_TP_MULT = 1.8             # Take-Profit = 1.8 x ATR
ATR_BE_MULT = 0.7             # Passage en Breakeven dès +0.7 x ATR
MIN_SL_PCT = 0.0035           # Plancher Stop-Loss minimal (0.35%)
MIN_ATR_PCT = 0.0012          # Filtre volatilité minimale (ATR / prix >= 0.12%)

# --- FILTRE DE VOLUME ---
VOL_SMA_PERIOD = 20           # Moyenne mobile du volume sur 20 bougies
MIN_VOL_MULT = 1.05           # Volume bougie clôturée >= 1.05 x moyenne récente

# --- STOP-LOSS JOURNALIER ---
MAX_DAILY_LOSSES = 3          # Coupe-circuit après 3 trades perdants sur la journée
MAX_DAILY_LOSS_PCT = 2.0      # Stop-loss journalier max en % du solde de référence du jour
CLOSE_POSITIONS_ON_DAILY_SL = False  # True = ferme aussi les positions ouvertes si SL journalier atteint

daily_losses = 0
daily_realized_pnl_usdc = 0.0
daily_start_equity = None
current_day = pd.Timestamp.now('UTC').date()


def send_telegram_message(message):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
            requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=10)
        except Exception as e:
            print(f"Erreur Telegram: {e}", flush=True)


cryptos = [
    'BTC/USDC:USDC',
    'ETH/USDC:USDC',
    'SOL/USDC:USDC',
]


def get_account_equity_usdc():
    try:
        balance = exchange.fetch_balance()
        usdc_info = balance.get('USDC') or {}
        total = usdc_info.get('total')
        if total is not None and float(total) > 0:
            return float(total)
        free = float(usdc_info.get('free') or 0)
        used = float(usdc_info.get('used') or 0)
        return free + used
    except Exception as e:
        print(f"⚠️ Impossible de récupérer l'équité USDC: {e}", flush=True)
        return None


def set_initial_leverage(symbol, leverage):
    try:
        exchange.load_markets()
        market = exchange.market(symbol)
        try:
            exchange.set_leverage(leverage, symbol)
        except TypeError:
            exchange.set_leverage(symbol, leverage)
        msg = f"⚙️ Levier réglé à {leverage}x sur {symbol} ({market.get('id', symbol)})"
        print(msg, flush=True)
        return True
    except Exception as e:
        msg = f"⚠️ Échec réglage levier {leverage}x sur {symbol}: {e}"
        print(msg, flush=True)
        send_telegram_message(msg)
        return False


def get_current_price(symbol, fallback_price):
    try:
        ticker = exchange.fetch_ticker(symbol)
        last_price = ticker.get('last') or ticker.get('close')
        if last_price is not None and float(last_price) > 0:
            return float(last_price)
    except Exception:
        pass
    return float(fallback_price)


def compute_indicators(df):
    df['EMA_9'] = df['close'].ewm(span=9, adjust=False).mean()
    df['EMA_21'] = df['close'].ewm(span=21, adjust=False).mean()
    df['EMA_50'] = df['close'].ewm(span=50, adjust=False).mean()

    # RSI (14)
    delta = df['close'].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-9)
    df['RSI_14'] = 100 - (100 / (1 + rs))

    # ATR (14)
    high_low = df['high'] - df['low']
    high_close = (df['high'] - df['close'].shift()).abs()
    low_close = (df['low'] - df['close'].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df['ATR_14'] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # Volume SMA
    df['VOL_SMA'] = df['volume'].rolling(window=VOL_SMA_PERIOD).mean()
    return df


def get_open_position(symbol):
    positions = exchange.fetch_positions([symbol])
    for pos in positions:
        contracts = float(pos.get('contracts') or 0)
        if contracts > 0:
            side = (pos.get('side') or '').lower()
            if side not in ('long', 'short'):
                side = 'long'
            entry_price = float(pos.get('entryPrice') or 0)
            if entry_price > 0:
                return {
                    'side': side,
                    'contracts': contracts,
                    'entry_price': entry_price,
                }
    return None


def close_position(symbol, pos, reason, price, pnl_pct):
    global daily_losses, daily_realized_pnl_usdc
    side = pos['side']
    contracts = pos['contracts']

    if side == 'long':
        exchange.create_order(symbol, 'market', 'sell', contracts)
        direction_label = "LONG"
    else:
        exchange.create_order(symbol, 'market', 'buy', contracts)
        direction_label = "SHORT"

    estimated_pnl_usdc = ORDER_SIZE_USDC * pnl_pct
    daily_realized_pnl_usdc += estimated_pnl_usdc

    if pnl_pct < 0:
        daily_losses += 1

    msg = (
        f"🔒 CLÔTURE {direction_label} ({reason}) sur {symbol}\n"
        f"Prix: {price}$ | PnL: {pnl_pct * 100:+.2f}% ({estimated_pnl_usdc:+.2f} USDC)\n"
        f"PnL jour: {daily_realized_pnl_usdc:+.2f} USDC | Pertes: {daily_losses}/{MAX_DAILY_LOSSES}"
    )
    print(msg, flush=True)
    send_telegram_message(msg)
    return msg


def is_daily_stop_hit():
    if daily_losses >= MAX_DAILY_LOSSES:
        return True, f"Limite de {MAX_DAILY_LOSSES} pertes atteinte"

    if daily_start_equity and daily_start_equity > 0:
        loss_pct = (-daily_realized_pnl_usdc / daily_start_equity) * 100
        if loss_pct >= MAX_DAILY_LOSS_PCT:
            return True, f"Stop-loss journalier atteint (-{loss_pct:.2f}% / -{MAX_DAILY_LOSS_PCT}%)"

    return False, ""


def check_signal(symbol, daily_stop_active=False):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=100)
        if not ohlcv or len(ohlcv) < 60:
            return f"❌ Pas assez de données pour {symbol}"

        df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
        df = compute_indicators(df)

        # Utilise la dernière bougie clôturée (iloc[-2]) pour éviter les signaux sur bougie incomplète
        prev_closed = df.iloc[-3]
        closed = df.iloc[-2]
        forming_close = float(df.iloc[-1]['close'])

        closed_price = float(closed['close'])
        live_price = get_current_price(symbol, forming_close)
        atr = float(closed['ATR_14'])
        rsi = float(closed['RSI_14'])
        vol = float(closed['volume'])
        vol_sma = float(closed['VOL_SMA']) if pd.notna(closed['VOL_SMA']) else 0.0

        if atr <= 0 or closed_price <= 0 or live_price <= 0:
            return f"⚠️ Données ATR ou prix invalides pour {symbol}"

        atr_ratio = atr / closed_price
        sl_dist_ratio = max(ATR_SL_MULT * atr_ratio, MIN_SL_PCT)
        tp_dist_ratio = max(ATR_TP_MULT * atr_ratio, sl_dist_ratio * 1.4)
        be_dist_ratio = ATR_BE_MULT * atr_ratio

        pos = get_open_position(symbol)

        # --- 1. GESTION POSITION OUVERTE (PRIX TEMPS RÉEL) ---
        if pos:
            entry = pos['entry_price']
            side = pos['side']

            if side == 'long':
                pnl_pct = (live_price - entry) / entry
            else:
                pnl_pct = (entry - live_price) / entry

            if daily_stop_active and CLOSE_POSITIONS_ON_DAILY_SL:
                return close_position(symbol, pos, "Stop-Loss Journalier", live_price, pnl_pct)

            if side == 'long':
                tp_price = entry * (1 + tp_dist_ratio)
                be_trigger_price = entry * (1 + be_dist_ratio)

                if live_price >= tp_price:
                    return close_position(symbol, pos, "Take-Profit ATR", live_price, pnl_pct)

                if live_price >= be_trigger_price:
                    sl_price = entry * 1.0005
                    sl_label = "Breakeven+"
                else:
                    sl_price = entry * (1 - sl_dist_ratio)
                    sl_label = "SL ATR"

                if live_price <= sl_price:
                    return close_position(symbol, pos, sl_label, live_price, pnl_pct)

                if closed['EMA_9'] < closed['EMA_21'] and pnl_pct > 0:
                    return close_position(symbol, pos, "Essoufflement EMA9<EMA21", live_price, pnl_pct)

                return f"🟢 LONG {symbol} | Entrée: {entry}$ | Actuel: {live_price}$ | PnL: {pnl_pct*100:+.2f}% | {sl_label}"

            else:  # SHORT
                tp_price = entry * (1 - tp_dist_ratio)
                be_trigger_price = entry * (1 - be_dist_ratio)

                if live_price <= tp_price:
                    return close_position(symbol, pos, "Take-Profit ATR", live_price, pnl_pct)

                if live_price <= be_trigger_price:
                    sl_price = entry * 0.9995
                    sl_label = "Breakeven+"
                else:
                    sl_price = entry * (1 + sl_dist_ratio)
                    sl_label = "SL ATR"

                if live_price >= sl_price:
                    return close_position(symbol, pos, sl_label, live_price, pnl_pct)

                if closed['EMA_9'] > closed['EMA_21'] and pnl_pct > 0:
                    return close_position(symbol, pos, "Rebond EMA9>EMA21", live_price, pnl_pct)

                return f"🔻 SHORT {symbol} | Entrée: {entry}$ | Actuel: {live_price}$ | PnL: {pnl_pct*100:+.2f}% | {sl_label}"

        # --- 2. RECHERCHE NOUVELLE ENTRÉE (SUR BOUGIE CLÔTURÉE) ---
        if daily_stop_active:
            return f"⛔ Stop-loss journalier actif : pas de nouvelle entrée sur {symbol}"

        if atr_ratio < MIN_ATR_PCT:
            return f"😴 Volatilité trop faible ({atr_ratio*100:.2f}%) sur {symbol}"

        vol_ratio = (vol / vol_sma) if vol_sma > 0 else 0.0
        if vol_sma <= 0 or vol_ratio < MIN_VOL_MULT:
            return f"🔇 Volume insuffisant ({vol_ratio:.2f}x < {MIN_VOL_MULT}x) sur {symbol}"

        balance = exchange.fetch_balance()
        free_usdc = float((balance.get('USDC') or {}).get('free') or 0)
        if free_usdc < (ORDER_SIZE_USDC / max(LEVERAGE, 1)):
            return f"⚠️ Solde insuffisant ({free_usdc:.2f} USDC) pour {symbol}"

        raw_amount = ORDER_SIZE_USDC / live_price
        amount = float(exchange.amount_to_precision(symbol, raw_amount))
        if amount <= 0:
            return f"⚠️ Taille nulle pour {symbol}"

        long_trend = closed_price > closed['EMA_50'] and closed['EMA_9'] > closed['EMA_21']
        long_trigger = (
            (prev_closed['EMA_9'] <= prev_closed['EMA_21'] and closed['EMA_9'] > closed['EMA_21'])
            or (closed['low'] <= closed['EMA_21'] * 1.0015 and closed_price > closed['EMA_21'])
        )
        long_rsi_ok = 46 <= rsi <= 67

        short_trend = closed_price < closed['EMA_50'] and closed['EMA_9'] < closed['EMA_21']
        short_trigger = (
            (prev_closed['EMA_9'] >= prev_closed['EMA_21'] and closed['EMA_9'] < closed['EMA_21'])
            or (closed['high'] >= closed['EMA_21'] * 0.9985 and closed_price < closed['EMA_21'])
        )
        short_rsi_ok = 33 <= rsi <= 54

        if long_trend and long_trigger and long_rsi_ok:
            exchange.create_order(symbol, 'market', 'buy', amount)
            sl_val = live_price * (1 - sl_dist_ratio)
            tp_val = live_price * (1 + tp_dist_ratio)
            msg = (
                f"⚡ ENTRÉE LONG (ATR + Vol {vol_ratio:.2f}x) sur {symbol} à {live_price}$\n"
                f"Taille: {amount} ({ORDER_SIZE_USDC} USDC @ {LEVERAGE}x) | RSI: {rsi:.1f}\n"
                f"SL: {sl_val:.4f}$ (-{sl_dist_ratio*100:.2f}%) | TP: {tp_val:.4f}$ (+{tp_dist_ratio*100:.2f}%)"
            )
            send_telegram_message(msg)
            return msg

        if short_trend and short_trigger and short_rsi_ok:
            exchange.create_order(symbol, 'market', 'sell', amount)
            sl_val = live_price * (1 + sl_dist_ratio)
            tp_val = live_price * (1 - tp_dist_ratio)
            msg = (
                f"⚡ ENTRÉE SHORT (ATR + Vol {vol_ratio:.2f}x) sur {symbol} à {live_price}$\n"
                f"Taille: {amount} ({ORDER_SIZE_USDC} USDC @ {LEVERAGE}x) | RSI: {rsi:.1f}\n"
                f"SL: {sl_val:.4f}$ (+{sl_dist_ratio*100:.2f}%) | TP: {tp_val:.4f}$ (-{tp_dist_ratio*100:.2f}%)"
            )
            send_telegram_message(msg)
            return msg

        return f"⚪ Veille {symbol} | Prix: {live_price}$ | RSI: {rsi:.1f} | Vol: {vol_ratio:.2f}x"

    except Exception as e:
        return f"❌ Erreur sur {symbol}: {e}"


def bot_loop():
    global daily_losses, daily_realized_pnl_usdc, daily_start_equity, current_day

    for crypto in cryptos:
        set_initial_leverage(crypto, LEVERAGE)
        time.sleep(0.5)

    daily_start_equity = get_account_equity_usdc()

    while True:
        today = pd.Timestamp.now('UTC').date()
        if today != current_day:
            current_day = today
            daily_losses = 0
            daily_realized_pnl_usdc = 0.0
            daily_start_equity = get_account_equity_usdc()

        if daily_start_equity is None:
            daily_start_equity = get_account_equity_usdc()

        stop_hit, stop_reason = is_daily_stop_hit()
        print(
            f"\n--- Scan Scalping | {pd.Timestamp.now('UTC')} | "
            f"PnL jour: {daily_realized_pnl_usdc:+.2f} USDC | Pertes: {daily_losses}/{MAX_DAILY_LOSSES} | "
            f"Stop jour: {'OUI (' + stop_reason + ')' if stop_hit else 'NON'} ---",
            flush=True
        )

        for crypto in cryptos:
            print(check_signal(crypto, daily_stop_active=stop_hit), flush=True)
            time.sleep(1)

        time.sleep(LOOP_INTERVAL)


@app.route('/')
def home():
    return "Bot Scalping Hyperliquid actif !"


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)
