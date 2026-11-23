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

# --- PARAMÈTRES SCALPING ---
TIMEFRAME = '5m'          # '1m', '3m', '5m' ou '15m'
LOOP_INTERVAL = 45        # Secondes entre deux analyses complètes
ORDER_SIZE_USDC = 10.0    # Montant en USDC par trade
TP_PCT = 0.008            # Take-Profit rapide : +0.8%
BE_TRIGGER_PCT = 0.004    # Passage en Breakeven dès +0.4%
SL_PCT = 0.005            # Stop-Loss initial serré : -0.5%
RSI_MAX_BUY = 68          # Évite d'acheter si le RSI est déjà trop chaud


def send_telegram_message(message):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
            requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=10)
        except Exception as e:
            print(f"Erreur Telegram: {e}", flush=True)


cryptos = [
    'BTC/USDC:USDC', 'ETH/USDC:USDC', 'SOL/USDC:USDC',
    'BNB/USDC:USDC', 'XRP/USDC:USDC', 'ADA/USDC:USDC',
    'AVAX/USDC:USDC', 'DOGE/USDC:USDC', 'LINK/USDC:USDC',
    'DOT/USDC:USDC'
]


def compute_indicators(df):
    df['EMA_9'] = df['close'].ewm(span=9, adjust=False).mean()
    df['EMA_21'] = df['close'].ewm(span=21, adjust=False).mean()
    df['EMA_50'] = df['close'].ewm(span=50, adjust=False).mean()

    # RSI (14 périodes)
    delta = df['close'].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-9)
    df['RSI_14'] = 100 - (100 / (1 + rs))

    # ATR (14 périodes) pour mesurer la volatilité
    high_low = df['high'] - df['low']
    high_close = (df['high'] - df['close'].shift()).abs()
    low_close = (df['low'] - df['close'].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df['ATR_14'] = tr.ewm(alpha=1/14, adjust=False).mean()
    return df


def check_signal(symbol):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=100)
        if not ohlcv or len(ohlcv) < 60:
            return f"❌ Pas assez de données pour {symbol}"

        df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
        df = compute_indicators(df)

        prev = df.iloc[-2]
        last = df.iloc[-1]
        price = float(last['close'])

        positions = exchange.fetch_positions([symbol])
        open_position = None
        for pos in positions:
            if pos.get('contracts') and float(pos['contracts']) > 0:
                open_position = pos
                break

        # --- GESTION D'UNE POSITION OUVERTE (SCALPING) ---
        if open_position:
            entry_price = float(open_position['entryPrice'])
            contracts = float(open_position['contracts'])
            pnl_pct = (price - entry_price) / entry_price

            # 1. Take-Profit rapide atteint
            if pnl_pct >= TP_PCT:
                exchange.create_market_sell_order(symbol, contracts)
                msg = f"🎯 TAKE PROFIT (+{pnl_pct*100:.2f}%) sur {symbol} à {price}$"
                send_telegram_message(msg)
                return msg

            # 2. Stop-Loss dynamique (Breakeven puis Stop serré)
            if pnl_pct >= BE_TRIGGER_PCT:
                stop_loss = entry_price * 1.0005  # Couvre les micro-frais
                sl_type = "Breakeven+"
            else:
                stop_loss = entry_price * (1 - SL_PCT)
                sl_type = f"Initial (-{SL_PCT*100:.1f}%)"

            if price <= stop_loss:
                exchange.create_market_sell_order(symbol, contracts)
                msg = f"🛑 STOP LOSS ({sl_type}) sur {symbol} à {price}$ (PnL: {pnl_pct*100:.2f}%)"
                send_telegram_message(msg)
                return msg

            # 3. Croisement baissier rapide EMA 9 sous EMA 21
            if last['EMA_9'] < last['EMA_21']:
                exchange.create_market_sell_order(symbol, contracts)
                msg = f"🔴 SORTIE MOMENTUM (EMA9 < EMA21) sur {symbol} à {price}$"
                send_telegram_message(msg)
                return msg

            return f"🟡 Scalping en cours {symbol} | Entrée: {entry_price:.4f}$ | Actuel: {price:.4f}$ | PnL: {pnl_pct*100:+.2f}% | {sl_type}"

        # --- RECHERCHE D'ENTRÉE (SCALPING LONG) ---
        else:
            # Tendance courte haussière + pullback/cassure EMA9/EMA21 + RSI sain
            uptrend_context = price > last['EMA_50'] and last['EMA_9'] > last['EMA_21']
            fresh_cross_or_bounce = (
                (prev['EMA_9'] <= prev['EMA_21'] and last['EMA_9'] > last['EMA_21'])
                or (last['low'] <= last['EMA_21'] * 1.001 and price > last['EMA_21'])
            )
            healthy_rsi = 45 <= last['RSI_14'] <= RSI_MAX_BUY

            if uptrend_context and fresh_cross_or_bounce and healthy_rsi:
                try:
                    balance = exchange.fetch_balance()
                    free_usdc = float(balance.get('USDC', {}).get('free', 0) or 0)

                    if free_usdc < ORDER_SIZE_USDC:
                        return f"⚠️ Solde insuffisant ({free_usdc:.2f} USDC) pour {symbol}"

                    raw_amount = ORDER_SIZE_USDC / price
                    amount = float(exchange.amount_to_precision(symbol, raw_amount))
                    if amount <= 0:
                        return f"⚠️ Taille calculée nulle pour {symbol}"

                    exchange.create_order(symbol, 'market', 'buy', amount)
                    msg = (
                        f"⚡ SCALP ACHAT sur {symbol} à {price}$\n"
                        f"Taille: {amount} {symbol.split('/')[0]} | RSI: {last['RSI_14']:.1f}\n"
                        f"TP: +{TP_PCT*100:.1f}% | SL: -{SL_PCT*100:.1f}%"
                    )
                    send_telegram_message(msg)
                    return msg
                except Exception as e:
                    return f"❌ Erreur achat {symbol}: {e}"

            return f"⚪ Veille {symbol} ({TIMEFRAME}) | Prix: {price:.4f}$ | RSI: {last['RSI_14']:.1f}"

    except Exception as e:
        return f"Erreur sur {symbol}: {e}"


def bot_loop():
    while True:
        print(f"\n--- Scan Scalping ({TIMEFRAME}) du {pd.Timestamp.now()} ---", flush=True)
        for crypto in cryptos:
            print(check_signal(crypto), flush=True)
            time.sleep(1)
        time.sleep(LOOP_INTERVAL)


@app.route('/')
def home():
    return "Bot Scalping Hyperliquid actif !"


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)
