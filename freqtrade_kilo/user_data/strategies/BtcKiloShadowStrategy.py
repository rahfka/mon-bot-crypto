"""BTC long/short Freqtrade strategy with Kilo as a non-blocking shadow analyst.

Safety contract:
- This strategy is configured for dry-run/paper first.
- Kilo never places orders, never changes stake/leverage/stop and never blocks
  an entry in shadow mode. It only writes an auditable opinion to a JSONL file.
- Deterministic rules own entry, sizing, leverage, stop and trailing.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from pandas import DataFrame

from freqtrade.strategy import IStrategy, Trade, informative, stoploss_from_absolute


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _atr(dataframe: DataFrame, period: int = 14) -> pd.Series:
    prev_close = dataframe["close"].shift(1)
    true_range = pd.concat(
        [
            dataframe["high"] - dataframe["low"],
            (dataframe["high"] - prev_close).abs(),
            (dataframe["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


class BtcKiloShadowStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    process_only_new_candles = True
    startup_candle_count = 300

    # Hard maximum loss on margin. With leverage 2 this is about -1.2% price.
    stoploss = -0.20  # hard cap margin at lev10 = 2% price; custom ATR stop tighter
    use_custom_stoploss = True
    trailing_stop = False

    # Let winners run; exits come from custom trailing / opposite structure.
    minimal_roi = {"0": 10.0}
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = True

    order_types = {
        "entry": "market",
        "exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": True,
        "stoploss_on_exchange_interval": 60,
    }
    order_time_in_force = {"entry": "GTC", "exit": "GTC"}

    protections = [
        {"method": "CooldownPeriod", "stop_duration_candles": 4},
        {
            "method": "StoplossGuard",
            "lookback_period_candles": 96,
            "trade_limit": 3,
            "stop_duration_candles": 96,
            "only_per_pair": False,
        },
        {
            "method": "MaxDrawdown",
            "lookback_period_candles": 672,
            "trade_limit": 20,
            "stop_duration_candles": 672,
            "max_allowed_drawdown": 0.05,
        },
    ]

    # 1R is defined from ATR at entry. These are price-distance multiples.
    atr_stop_multiple = 2.5
    gold_atr_stop_multiple = 3.0
    breakeven_r = 0.5
    trail_start_r = 0.75
    trail_distance_r = 0.35
    target_r = 2.0

    def informative_pairs(self):
        pairs = []
        whitelist = []
        try:
            whitelist = self.dp.current_whitelist()
        except Exception:
            whitelist = []
        for pair in whitelist or ["BTC/USDC:USDC"]:
            pairs += [(pair, "1h"), (pair, "4h")]
        return pairs

    @informative("1h")
    def populate_indicators_1h(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema20"] = _ema(dataframe["close"], 20)
        dataframe["ema50"] = _ema(dataframe["close"], 50)
        dataframe["rsi"] = _rsi(dataframe["close"])
        dataframe["atr"] = _atr(dataframe)
        return dataframe

    @informative("4h")
    def populate_indicators_4h(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema20"] = _ema(dataframe["close"], 20)
        dataframe["ema50"] = _ema(dataframe["close"], 50)
        dataframe["rsi"] = _rsi(dataframe["close"])
        dataframe["atr"] = _atr(dataframe)
        return dataframe

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema20"] = _ema(dataframe["close"], 20)
        dataframe["ema50"] = _ema(dataframe["close"], 50)
        dataframe["rsi"] = _rsi(dataframe["close"])
        dataframe["atr"] = _atr(dataframe)
        dataframe["atr_pct"] = dataframe["atr"] / dataframe["close"]
        dataframe["volume_ma"] = dataframe["volume"].rolling(20).mean()
        dataframe["range_high_20"] = dataframe["high"].shift(1).rolling(20).max()
        dataframe["range_low_20"] = dataframe["low"].shift(1).rolling(20).min()
        dataframe["donch_high_30"] = dataframe["high"].shift(1).rolling(30).max()
        dataframe["donch_low_30"] = dataframe["low"].shift(1).rolling(30).min()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata.get("pair", "")
        if "GOLD" in pair:
            long_sig = (dataframe["rsi"].shift(1) < 35) & (dataframe["rsi"] >= 35)
            short_sig = (dataframe["rsi"].shift(1) > 65) & (dataframe["rsi"] <= 65)
            dataframe.loc[long_sig, ["enter_long", "enter_tag"]] = (1, "gold_rsi35_meanrev")
            dataframe.loc[short_sig, ["enter_short", "enter_tag"]] = (1, "gold_rsi65_meanrev")
        else:
            long_sig = dataframe["close"] > dataframe["donch_high_30"]
            short_sig = dataframe["close"] < dataframe["donch_low_30"]
            dataframe.loc[long_sig, ["enter_long", "enter_tag"]] = (1, "btc_donchian30_long")
            dataframe.loc[short_sig, ["enter_short", "enter_tag"]] = (1, "btc_donchian30_short")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    def leverage(self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kwargs):
        return min(10.0, max_leverage)

    def custom_stake_amount(self, pair, current_time, current_rate, proposed_stake, min_stake, max_stake, leverage, entry_tag, side, **kwargs):
        # Prudent margin: notional target 16 USDC at lev10 (backtest 14.16),
        # cap 5% wallet margin per position, exchange minimum wins.
        stake = min(16.0 / max(leverage, 1.0), max_stake * 0.05)
        if min_stake:
            stake = max(stake, min_stake)
        return min(stake, max_stake)

    def _entry_atr_distance(self, pair, trade) -> float:
        mult = self.gold_atr_stop_multiple if "GOLD" in pair else self.atr_stop_multiple
        try:
            df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            past = df[df["date"] <= trade.open_date_utc]
            atr = float(past.iloc[-1]["atr"]) if len(past) else 0.0
            if atr > 0 and trade.open_rate:
                return min(mult * atr / float(trade.open_rate), 0.02)
        except Exception:
            pass
        return 0.0107 if "GOLD" not in pair else 0.008

    def _initial_risk_distance(self, trade: Trade) -> float:
        # Recover the intended 1R price distance from the hard stop:
        # stoploss is on margin; divide by leverage to get price distance.
        lev = float(getattr(trade, "leverage", 1.0) or 1.0)
        return abs(self.stoploss) / lev

    def custom_stoploss(self, pair, trade, current_time, current_rate, current_profit, after_fill, **kwargs):
        lev = float(getattr(trade, "leverage", 10.0) or 10.0)
        return -min(self._entry_atr_distance(pair, trade) * lev, 0.20)

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        lev = float(getattr(trade, "leverage", 10.0) or 10.0)
        if current_profit >= self.target_r * self._entry_atr_distance(pair, trade) * lev:
            return "target_2R"
        return None

    def confirm_trade_entry(self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs) -> bool:
        # Shadow only: record Kilo opinion, never block/change the trade.
        try:
            self._record_kilo_shadow(pair, rate, current_time, entry_tag, side)
        except Exception as exc:  # Kilo failure must never break trading logic.
            self._append_shadow({"event": "kilo_error", "error": type(exc).__name__, "side": side})
        return True

    def _shadow_path(self) -> Path:
        root = Path(os.environ.get("CRYPTO_FREQ_KILO_HOME", Path(__file__).resolve().parents[2]))
        path = root / "state" / "kilo-shadow.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _append_shadow(self, payload: dict) -> None:
        payload = {"ts": datetime.now(timezone.utc).isoformat(), **payload}
        with self._shadow_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _record_kilo_shadow(self, pair, rate, current_time, entry_tag, side) -> None:
        # No network calls in backtesting/hyperopt.
        runmode = str(getattr(getattr(self, "dp", None), "runmode", "")).lower()
        if "backtest" in runmode or "hyperopt" in runmode:
            return
        api_key = os.environ.get("KILO_API_KEY", "").strip()
        model = os.environ.get("KILO_MODEL", "kilo-auto/free")
        prompt = {
            "pair": pair,
            "strategy_side": side,
            "entry_tag": entry_tag,
            "rate": rate,
            "time_utc": current_time.isoformat() if hasattr(current_time, "isoformat") else str(current_time),
            "instruction": "Tu es un second avis shadow. Réponds uniquement JSON: {\"avis\":\"long|short|attendre\",\"confiance\":0-100,\"raison\":\"max 20 mots\"}. Ne promets aucun profit.",
        }
        body = json.dumps(
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": "Analyste crypto prudent. JSON uniquement."},
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
                "temperature": 0,
                "max_tokens": 160,
            }
        ).encode()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(
            "https://ai-gateway.kilo.ai/api/v1/chat/completions",
            data=body,
            headers=headers,
            method="POST",
        )
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
            content = data["choices"][0]["message"]["content"]
            self._append_shadow(
                {
                    "event": "kilo_opinion",
                    "pair": pair,
                    "strategy_side": side,
                    "rate": rate,
                    "model": model,
                    "authenticated": bool(api_key),
                    "latency_s": round(time.time() - started, 2),
                    "opinion_raw": content[:1000],
                }
            )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            self._append_shadow(
                {
                    "event": "kilo_http_error",
                    "pair": pair,
                    "strategy_side": side,
                    "rate": rate,
                    "model": model,
                    "authenticated": bool(api_key),
                    "http_status": exc.code,
                    "detail": detail,
                }
            )
