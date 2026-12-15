"""Tests des garde-fous de sécurité (PR P0 Sécurité).

Ces tests n'exécutent aucun ordre : la boucle du bot est désactivée
et le mode DRY_RUN est forcé avant l'import du module.
"""

import os

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "true")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import bot  # noqa: E402


def test_daily_limits_have_safe_defaults():
    assert bot.MAX_DAILY_LOSS_PCT == 3.0
    assert bot.MAX_CONSECUTIVE_LOSSES == 3
    assert bot.MAX_DAILY_LOSSES == 5
    assert bot.MAX_DAILY_TRADES == 20
    assert bot.CLOSE_POSITIONS_ON_DAILY_SL is True


def test_daily_stop_triggers_on_loss_pct(monkeypatch):
    monkeypatch.setattr(bot, "daily_trades", 0)
    monkeypatch.setattr(bot, "daily_losses", 0)
    monkeypatch.setattr(bot, "consecutive_losses", 0)
    monkeypatch.setattr(bot, "daily_start_equity", 100.0)
    monkeypatch.setattr(bot, "daily_realized_pnl_usdc", -3.5)
    hit, reason = bot.is_daily_stop_hit()
    assert hit is True
    assert "Stop journalier" in reason


def test_daily_stop_triggers_on_consecutive_losses(monkeypatch):
    monkeypatch.setattr(bot, "daily_trades", 3)
    monkeypatch.setattr(bot, "daily_losses", 3)
    monkeypatch.setattr(bot, "consecutive_losses", 3)
    monkeypatch.setattr(bot, "daily_start_equity", 100.0)
    monkeypatch.setattr(bot, "daily_realized_pnl_usdc", -1.0)
    hit, _reason = bot.is_daily_stop_hit()
    assert hit is True


def test_auth_fails_closed_without_configured_token(monkeypatch):
    monkeypatch.setattr(bot, "DASHBOARD_TOKEN", "")
    with bot.app.test_request_context(headers={"X-Dashboard-Token": "anything"}):
        assert bot.is_authorized() is False


def test_auth_accepts_header_token(monkeypatch):
    monkeypatch.setattr(bot, "DASHBOARD_TOKEN", "test-token-1234567890")
    with bot.app.test_request_context(headers={"X-Dashboard-Token": "test-token-1234567890"}):
        assert bot.is_authorized() is True
    with bot.app.test_request_context(headers={"Authorization": "Bearer test-token-1234567890"}):
        assert bot.is_authorized() is True


def test_auth_rejects_wrong_and_query_tokens(monkeypatch):
    monkeypatch.setattr(bot, "DASHBOARD_TOKEN", "test-token-1234567890")
    with bot.app.test_request_context(headers={"X-Dashboard-Token": "wrong"}):
        assert bot.is_authorized() is False
    # Le token en query string n'est plus accepté (fuite dans les historiques/journaux).
    with bot.app.test_request_context("/?token=test-token-1234567890"):
        assert bot.is_authorized() is False


def test_status_requires_auth(monkeypatch):
    monkeypatch.setattr(bot, "DASHBOARD_TOKEN", "test-token-1234567890")
    client = bot.app.test_client()
    assert client.get("/status").status_code == 401
    resp = client.get("/status", headers={"X-Dashboard-Token": "test-token-1234567890"})
    assert resp.status_code == 200
    assert "brain_url" not in resp.get_json()
