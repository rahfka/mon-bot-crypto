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

# --- PARAMÈTRES SCALPING BIDIRECTIONNEL (ATR) ---
TIMEFRAME = '5m'
LOOP_INTERVAL = 45          # Secondes entre deux cycles d'analyse
ORDER_SIZE_USDC = 15.0      # Taille nominale par trade en USDC

ATR_SL_MULT = 1.2           # Stop-Loss initial = 1.2 x ATR
ATR_TP_MULT = 1.8           # Take-Profit = 1.8 x ATR (Risk/Reward ~ 1:1.5)
ATR_BE_MULT = 0.7           # Passage en Breakeven dès +0.7 x ATR
MIN_SL_PCT = 0.0035         # Plancher Stop-Loss minimal (0.35%) pour éviter le bruit
MIN_ATR_PCT = 0.0012        # Filtre volatilité minimale (ATR / prix >= 0.12%)

MAX_DAILY_LOSSES = 3        # Coupe-circuit : arrêt après 3 pertes sur la journée UTC

daily_losses = 0
current_day = pd.Timestamp.utcnow().date()


def send_telegram_message(message):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
            requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=10)
        except Exception as e:
            print(f"Erreur Telegram: {e}", flush=True)


# Paires liquides recommandées pour le scalping
cryptos = [
    'BTC/USDC:USDC',
    'ETH/USDC:USDC',
    'SOL/USDC:USDC',
]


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
    global daily_losses
    side = pos['side']
    contracts = pos['contracts']

    if side == 'long':
        exchange.create_order(symbol, 'market', 'sell', contracts)
        direction_label = "LONG"
    else:
        exchange.create_order(symbol, 'market', 'buy', contracts)
        direction_label = "SHORT"

    if pnl_pct < 0:
        daily_losses += 1

    msg = (
        f"🔒 CLÔTURE {direction_label} ({reason}) sur {symbol}\n"
        f"Prix: {price}$ | PnL estimé: {pnl_pct * 100:+.2f}%\n"
        f"Pertes du jour: {daily_losses}/{MAX_DAILY_LOSSES}"
    )
    print(msg, flush=True)
    send_telegram_message(msg)
    return msg


def check_signal(symbol, allow_new_entries=True):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=100)
        if not ohlcv or len(ohlcv) < 60:
            return f"❌ Pas assez de données pour {symbol}"

        df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
        df = compute_indicators(df)

        prev = df.iloc[-2]
        last = df.iloc[-1]
        price = float(last['close'])
        atr = float(last['ATR_14'])
        rsi = float(last['RSI_14'])

        if atr <= 0 or price <= 0:
            return f"⚠️ ATR ou prix invalide pour {symbol}"

        # Distance ATR convertie en ratio de prix
        atr_ratio = atr / price
        sl_dist_ratio = max(ATR_SL_MULT * atr_ratio, MIN_SL_PCT)
        tp_dist_ratio = max(ATR_TP_MULT * atr_ratio, sl_dist_ratio * 1.4)
        be_dist_ratio = ATR_BE_MULT * atr_ratio

        pos = get_open_position(symbol)

        # --- 1. GESTION POSITION OUVERTE ---
        if pos:
            entry = pos['entry_price']
            side = pos['side']

            if side == 'long':
                pnl_pct = (price - entry) / entry
                tp_price = entry * (1 + tp_dist_ratio)
                be_trigger_price = entry * (1 + be_dist_ratio)

                if price >= tp_price:
                    return close_position(symbol, pos, "Take-Profit ATR", price, pnl_pct)

                if price >= be_trigger_price:
                    sl_price = entry * 1.0005  # Breakeven sécurisé
                    sl_label = "Breakeven+"
                else:
                    sl_price = entry * (1 - sl_dist_ratio)
                    sl_label = "SL ATR"

                if price <= sl_price:
                    return close_position(symbol, pos, sl_label, price, pnl_pct)

                if last['EMA_9'] < last['EMA_21'] and pnl_pct > 0:
                    return close_position(symbol, pos, "Essoufflement EMA9<EMA21", price, pnl_pct)

                return f"🟢 LONG {symbol} | Entrée: {entry}$ | Actuel: {price}$ | PnL: {pnl_pct*100:+.2f}% | {sl_label}"

            else:  # SHORT
                pnl_pct = (entry - price) / entry
                tp_price = entry * (1 - tp_dist_ratio)
                be_trigger_price = entry * (1 - be_dist_ratio)

                if price <= tp_price:
                    return close_position(symbol, pos, "Take-Profit ATR", price, pnl_pct)

                if price <= be_trigger_price:
                    sl_price = entry * 0.9995  # Breakeven sécurisé en short
                    sl_label = "Breakeven+"
                else:
                    sl_price = entry * (1 + sl_dist_ratio)
                    sl_label = "SL ATR"

                if price >= sl_price:
                    return close_position(symbol, pos, sl_label, price, pnl_pct)

                if last['EMA_9'] > last['EMA_21'] and pnl_pct > 0:
                    return close_position(symbol, pos, "Rebond EMA9>EMA21", price, pnl_pct)

                return f"🔻 SHORT {symbol} | Entrée: {entry}$ | Actuel: {price}$ | PnL: {pnl_pct*100:+.2f}% | {sl_label}"

        # --- 2. RECHERCHE NOUVELLE ENTRÉE (LONG OU SHORT) ---
        if not allow_new_entries:
            return f"⛔ Kill Switch actif : pas de nouvelle entrée sur {symbol}"

        if atr_ratio < MIN_ATR_PCT:
            return f"😴 Volatilité trop faible ({atr_ratio*100:.2f}%) sur {symbol}"

        balance = exchange.fetch_balance()
        free_usdc = float(balance.get('USDC', {}).get('free', 0) or 0)
        if free_usdc < ORDER_SIZE_USDC:
            return f"⚠️ Solde insuffisant ({free_usdc:.2f} USDC) pour {symbol}"

        raw_amount = ORDER_SIZE_USDC / price
        amount = float(exchange.amount_to_precision(symbol, raw_amount))
        if amount <= 0:
            return f"⚠️ Taille nulle pour {symbol}"

        # Setup LONG : biais haussier + pullback/cassure EMA21 + RSI sain
        long_trend = price > last['EMA_50'] and last['EMA_9'] > last['EMA_21']
        long_trigger = (
            (prev['EMA_9'] <= prev['EMA_21'] and last['EMA_9'] > last['EMA_21'])
            or (last['low'] <= last['EMA_21'] * 1.0015 and price > last['EMA_21'])
        )
        long_rsi_ok = 46 <= rsi <= 67

        # Setup SHORT : biais baissier + rejet/cassure EMA21 + RSI sain
        short_trend = price < last['EMA_50'] and last['EMA_9'] < last['EMA_21']
        short_trigger = (
            (prev['EMA_9'] >= prev['EMA_21'] and last['EMA_9'] < last['EMA_21'])
            or (last['high'] >= last['EMA_21'] * 0.9985 and price < last['EMA_21'])
        )
        short_rsi_ok = 33 <= rsi <= 54

        if long_trend and long_trigger and long_rsi_ok:
            exchange.create_order(symbol, 'market', 'buy', amount)
            sl_val = price * (1 - sl_dist_ratio)
            tp_val = price * (1 + tp_dist_ratio)
            msg = (
                f"⚡ ENTRÉE LONG (ATR) sur {symbol} à {price}$\n"
                f"Taille: {amount} | RSI: {rsi:.1f} | ATR: {atr_ratio*100:.2f}%\n"
                f"SL: {sl_val:.4f}$ (-{sl_dist_ratio*100:.2f}%) | TP: {tp_val:.4f}$ (+{tp_dist_ratio*100:.2f}%)"
            )
            send_telegram_message(msg)
            return msg

        if short_trend and short_trigger and short_rsi_ok:
            exchange.create_order(symbol, 'market', 'sell', amount)
            sl_val = price * (1 + sl_dist_ratio)
            tp_val = price * (1 - tp_dist_ratio)
            msg = (
                f"⚡ ENTRÉE SHORT (ATR) sur {symbol} à {price}$\n"
                f"Taille: {amount} | RSI: {rsi:.1f} | ATR: {atr_ratio*100:.2f}%\n"
                f"SL: {sl_val:.4f}$ (+{sl_dist_ratio*100:.2f}%) | TP: {tp_val:.4f}$ (-{tp_dist_ratio*100:.2f}%)"
            )
            send_telegram_message(msg)
            return msg

        return f"⚪ Veille {symbol} | Prix: {price}$ | RSI: {rsi:.1f} | ATR: {atr_ratio*100:.2f}%"

    except Exception as e:
        return f"❌ Erreur sur {symbol}: {e}"


def bot_loop():
    global daily_losses, current_day
    while True:
        today = pd.Timestamp.utcnow().date()
        if today != current_day:
            current_day = today
            daily_losses = 0

        allow_entries = daily_losses < MAX_DAILY_LOSSES
        print(f"\n--- Scan Scalping ATR ({TIMEFRAME}) | {pd.Timestamp.utcnow()} | Pertes jour: {daily_losses}/{MAX_DAILY_LOSSES} ---", flush=True)

        for crypto in cryptos:
            print(check_signal(crypto, allow_new_entries=allow_entries), flush=True)
            time.sleep(1)

        time.sleep(LOOP_INTERVAL)


@app.route('/')
def home():
    return "Bot Scalping Hyperliquid (Long/Short + ATR) actif !"


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)
