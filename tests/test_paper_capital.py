"""Tests du capital simulé du paper trading."""

import os

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "true")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import bot  # noqa: E402


def test_dry_balance_uses_configured_capital(monkeypatch):
    monkeypatch.setattr(bot, "DRY_RUN", True)
    monkeypatch.setattr(bot, "DRY_RUN_BALANCE_USDC", 36.38)
    monkeypatch.setattr(bot, "dry_realized_total_usdc", 0.0)
    monkeypatch.setattr(bot, "dry_run_positions", {})
    free, total = bot.get_free_and_total_usdc()
    assert total == 36.38
    assert free == 36.38


def test_dry_balance_compounds_realized_pnl(monkeypatch):
    monkeypatch.setattr(bot, "DRY_RUN", True)
    monkeypatch.setattr(bot, "DRY_RUN_BALANCE_USDC", 36.38)
    monkeypatch.setattr(bot, "dry_realized_total_usdc", 2.5)
    monkeypatch.setattr(bot, "dry_run_positions", {"BTC/USDC:USDC": {"margin_used": 5.0}})
    free, total = bot.get_free_and_total_usdc()
    assert total == 38.88
    assert free == 33.88


def test_status_exposes_copy_settings(monkeypatch):
    monkeypatch.setattr(bot, "DASHBOARD_TOKEN", "test-token-1234567890")
    monkeypatch.setattr(bot, "DRY_RUN", True)
    client = bot.app.test_client()
    resp = client.get("/status", headers={"X-Dashboard-Token": "test-token-1234567890"})
    assert resp.status_code == 200
    ct = resp.get_json()["copy_trading"]
    assert ct["dry_run"] is True
    assert ct["settings"]["risk_pct_per_trade"] == 1.0
    assert ct["settings"]["max_leverage"] == 10
    assert ct["settings"]["max_entry_deviation_pct"] == 0.25
