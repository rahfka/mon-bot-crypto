"""Variante biais 15h shadow : aucun ordre, logique pure + intégration bot."""
import os
from datetime import datetime, timezone

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import bot  # noqa: E402
import preopen_bias_shadow as pbs  # noqa: E402

# Mercredi 2026-12-23 : 15:00 Paris = 14:00 UTC, 17:30 Paris = 16:30 UTC.
DECISION = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)


def _candles(start_hm, closes, spread=20.0):
    start = datetime(2026, 12, 23, start_hm[0], start_hm[1], tzinfo=timezone.utc)
    base = int(start.timestamp() * 1000)
    return [[base + i * 60_000, c, c + spread, c - spread, c, 1.0]
            for i, c in enumerate(closes)]


def test_window_paris_weekday():
    w = pbs.session_window(DECISION)
    assert w["is_weekday"] and w["in_decision_window"]
    assert w["bias_start_utc"].hour == 13 and w["bias_start_utc"].minute == 30
    assert w["exit_utc"].hour == 16 and w["exit_utc"].minute == 30
    sat = pbs.session_window(datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc))
    assert sat["is_weekday"] is False


def test_bias_short_weakening_like_2026_12_24():
    closes = [48600 - i * 12 for i in range(30)]  # chute régulière 14:30-15:00
    w = pbs.session_window(DECISION)
    bias = pbs.evaluate_bias(_candles((13, 30), closes),
                             w["bias_start_utc"], w["decision_utc"],
                             rsi7_15m=38.0, adx_15m=22.0)
    assert bias["side"] == "short" and bias["score"] <= -2
    assert bias["entry"] == closes[-1]
    assert bias["stop"] >= bias["range_high"]
    assert bias["stop_pct"] >= 0.35 - 1e-9
    assert abs((bias["entry"] - bias["tp"]) - 2 * bias["risk_dist"]) < 1e-6


def test_bias_long_and_neutral():
    w = pbs.session_window(DECISION)
    up = [48000 + i * 12 for i in range(30)]
    bias = pbs.evaluate_bias(_candles((13, 30), up), w["bias_start_utc"],
                             w["decision_utc"], rsi7_15m=62.0, adx_15m=10.0)
    assert bias["side"] == "long"
    flat = [48300 + (5 if i % 2 else -5) for i in range(30)]
    neutral = pbs.evaluate_bias(_candles((13, 30), flat), w["bias_start_utc"],
                                w["decision_utc"], rsi7_15m=50.0, adx_15m=30.0)
    assert neutral["side"] is None  # ADX seul ne crée pas de direction


def test_bias_insufficient_coverage():
    w = pbs.session_window(DECISION)
    assert pbs.evaluate_bias(_candles((13, 30), [48000] * 10),
                             w["bias_start_utc"], w["decision_utc"]) is None


def _open_short():
    w = pbs.session_window(DECISION)
    closes = [48600 - i * 12 for i in range(30)]
    bias = pbs.evaluate_bias(_candles((13, 30), closes),
                             w["bias_start_utc"], w["decision_utc"],
                             rsi7_15m=38.0, adx_15m=22.0)
    return w, pbs.open_shadow(w["date_paris"], bias)


def test_update_tp_sl_time_and_stop_priority():
    w, pos = _open_short()
    tp_candles = _candles((14, 0), [pos["entry"] - 50] * 5)
    tp_candles[-1][3] = pos["tp"] - 1  # low touche le TP
    closed = pbs.update_shadow(pos, tp_candles, w["decision_utc"],
                               w["exit_utc"], DECISION)
    assert closed["reason"] == "TP" and closed["r"] > 1.8  # 2R - frais

    both = _candles((14, 0), [pos["entry"]])
    both[0][2] = pos["stop"] + 1
    both[0][3] = pos["tp"] - 1
    closed = pbs.update_shadow(pos, both, w["decision_utc"], w["exit_utc"], DECISION)
    assert closed["reason"] == "SL" and closed["r"] < -1.0

    later = _candles((14, 0), [pos["entry"] - 30] * 150)
    closed = pbs.update_shadow(pos, later, w["decision_utc"], w["exit_utc"],
                               w["exit_utc"])
    assert closed["reason"] == "TIME_1730"


def test_compare_with_oco_and_stats():
    _w, pos = _open_short()
    closed = {**pos, "status": "closed", "r": 1.2}
    cmp_ = pbs.compare_with_oco(closed, [
        {"date_ny": pos["date_paris"], "side": "short", "r": 0.4}])
    assert cmp_["same_direction"] is True and abs(cmp_["delta_r"] - 0.8) < 1e-9
    stats = pbs.shadow_stats([closed, {**closed, "r": -1.1}])
    assert stats["closed"] == 2 and stats["wins"] == 1


def test_bot_cycle_shadow_only_no_orders(monkeypatch):
    """Le cycle bot journalise sans jamais appeler l'exchange en écriture."""
    closes = [48600 - i * 12 for i in range(30)]
    candles = _candles((13, 30), closes)

    def fake_fetch(symbol, timeframe="1m", limit=90, dex_key=None):
        return candles

    monkeypatch.setattr(bot, "_fetch_ohlcv_safe", fake_fetch)
    monkeypatch.setattr(bot, "_pro_tf_snapshot",
                        lambda s, tf, lim: {"rsi7": 38.0, "adx": 22.0})
    monkeypatch.setattr(bot, "preopen_bias_shadow_state", {})
    monkeypatch.setattr(bot, "preopen_bias_shadow_journal", [])
    bot.execute_preopen_bias_shadow_cycle(DECISION)
    assert bot.preopen_bias_shadow_state["status"] == "open"
    assert bot.preopen_bias_shadow_state["side"] == "short"
    # Idempotent : un 2e cycle dans la fenêtre ne rouvre pas.
    bot.execute_preopen_bias_shadow_cycle(DECISION)
    assert len(bot.preopen_bias_shadow_journal) == 1
