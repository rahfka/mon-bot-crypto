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
    stoploss = -0.024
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
    atr_stop_multiple = 1.2
    breakeven_r = 0.5
    trail_start_r = 0.75
    trail_distance_r = 0.35
    target_r = 2.5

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
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        # Informative columns are suffixed _1h / _4h by Freqtrade.
        long_trend = (
            (dataframe["ema20_4h"] > dataframe["ema50_4h"])
            & (dataframe["close_1h"] > dataframe["ema20_1h"])
            & (dataframe["ema20_1h"] > dataframe["ema50_1h"])
        )
        short_trend = (
            (dataframe["ema20_4h"] < dataframe["ema50_4h"])
            & (dataframe["close_1h"] < dataframe["ema20_1h"])
            & (dataframe["ema20_1h"] < dataframe["ema50_1h"])
        )
        # Pullback reclaim/rejection on 15m, not chasing a vertical candle.
        long_trigger = (
            (dataframe["close"].shift(1) <= dataframe["ema20"].shift(1))
            & (dataframe["close"] > dataframe["ema20"])
            & (dataframe["close"] > dataframe["open"])
        )
        short_trigger = (
            (dataframe["close"].shift(1) >= dataframe["ema20"].shift(1))
            & (dataframe["close"] < dataframe["ema20"])
            & (dataframe["close"] < dataframe["open"])
        )
        sane_volatility = dataframe["atr_pct"].between(0.0005, 0.01)
        enough_volume = dataframe["volume"] > (0.7 * dataframe["volume_ma"])

        dataframe.loc[
            long_trend
            & long_trigger
            & sane_volatility
            & enough_volume
            & dataframe["rsi"].between(45, 68),
            ["enter_long", "enter_tag"],
        ] = (1, "btc_long_4h_1h_pullback")
        dataframe.loc[
            short_trend
            & short_trigger
            & sane_volatility
            & enough_volume
            & dataframe["rsi"].between(32, 55),
            ["enter_short", "enter_tag"],
        ] = (1, "btc_short_4h_1h_pullback")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["ema20_4h"] < dataframe["ema50_4h"])
            & (dataframe["close"] < dataframe["ema50"]),
            ["exit_long", "exit_tag"],
        ] = (1, "structure_long_broken")
        dataframe.loc[
            (dataframe["ema20_4h"] > dataframe["ema50_4h"])
            & (dataframe["close"] > dataframe["ema50"]),
            ["exit_short", "exit_tag"],
        ] = (1, "structure_short_broken")
        return dataframe

    def leverage(self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kwargs):
        return min(2.0, max_leverage)

    def custom_stake_amount(self, pair, current_time, current_rate, proposed_stake, min_stake, max_stake, leverage, entry_tag, side, **kwargs):
        """Risk about 0.5% of paper wallet if the ATR stop is hit.

        Freqtrade stake is margin. Notional = stake * leverage.
        We approximate stop distance with the hard price stop (1.2% at lev 2)
        and cap stake at 25% of available wallet. Exchange minimum wins.
        """
        wallet = max_stake
        risk_budget = wallet * 0.005
        stop_price_distance = abs(self.stoploss) / max(leverage, 1.0)
        stake_for_risk = risk_budget / max(stop_price_distance * leverage, 1e-9)
        stake = min(stake_for_risk, wallet * 0.25, proposed_stake if proposed_stake else wallet)
        if min_stake:
            stake = max(stake, min_stake)
        return min(stake, max_stake)

    def _initial_risk_distance(self, trade: Trade) -> float:
        # Recover the intended 1R price distance from the hard stop:
        # stoploss is on margin; divide by leverage to get price distance.
        lev = float(getattr(trade, "leverage", 1.0) or 1.0)
        return abs(self.stoploss) / lev

    def custom_stoploss(self, pair, trade, current_time, current_rate, current_profit, after_fill, **kwargs):
        """Breakeven at +0.5R, then trail 0.35R behind price from +0.75R.

        current_profit is margin profit ratio. Convert R using hard-stop risk:
        1R margin profit = abs(stoploss). The returned value is distance from
        current_rate, as required by Freqtrade.
        """
        risk_margin = abs(self.stoploss)
        profit_r = current_profit / risk_margin if risk_margin else 0.0
        open_rate = float(trade.open_rate)
        is_short = bool(getattr(trade, "is_short", False))

        if profit_r >= self.trail_start_r:
            trail_distance_price = current_rate * self._initial_risk_distance(trade) * self.trail_distance_r
            if is_short:
                stop_price = current_rate + trail_distance_price
            else:
                stop_price = current_rate - trail_distance_price
            lev = float(getattr(trade, "leverage", 1.0) or 1.0)
            return -stoploss_from_absolute(stop_price, current_rate, is_short=is_short, leverage=lev)
        if profit_r >= self.breakeven_r:
            # Small buffer for fees/slippage: 0.05R beyond entry.
            buffer_price = open_rate * self._initial_risk_distance(trade) * 0.05
            stop_price = open_rate - buffer_price if is_short else open_rate + buffer_price
            lev = float(getattr(trade, "leverage", 1.0) or 1.0)
            return -stoploss_from_absolute(stop_price, current_rate, is_short=is_short, leverage=lev)
        return self.stoploss

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        profit_r = current_profit / abs(self.stoploss)
        if profit_r >= self.target_r:
            return "target_2_5R"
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
