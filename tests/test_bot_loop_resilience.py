import os
os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")
import bot

def test_backoff_rate_limit_and_network():
    assert bot.loop_error_backoff_seconds(RuntimeError("429 Too Many Requests"), 1) == 60
    assert bot.loop_error_backoff_seconds(RuntimeError("429"), 3) == 240
    assert bot.loop_error_backoff_seconds(RuntimeError("429"), 9) == 300
    assert bot.loop_error_backoff_seconds(ConnectionError("down"), 1) == 15
    assert bot.loop_error_backoff_seconds(ConnectionError("down"), 3) == 60

def test_health_dead_loop(monkeypatch):
    monkeypatch.setattr(bot, "RUN_BOT_LOOP", True)
    monkeypatch.setattr(bot, "bot_thread", None)
    monkeypatch.setattr(bot, "bot_loop_last_heartbeat_ts", 1000.0)
    assert bot.bot_health_status(now_ts=1010.0) == ("degraded", 503)

def test_health_alive_fresh(monkeypatch):
    class T:
        def is_alive(self): return True
    monkeypatch.setattr(bot, "RUN_BOT_LOOP", True)
    monkeypatch.setattr(bot, "bot_thread", T())
    monkeypatch.setattr(bot, "bot_loop_last_heartbeat_ts", 1000.0)
    assert bot.bot_health_status(now_ts=1100.0) == ("ok", 200)
    assert bot.bot_health_status(now_ts=2000.0) == ("degraded", 503)
