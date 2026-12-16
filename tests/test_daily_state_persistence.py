"""Tests de persistance des compteurs journaliers (fichier + brainbot)."""

import pandas as pd

import bot


def _today():
    return str(pd.Timestamp.now("UTC").date())


def _reset_counters():
    with bot.state_lock:
        bot.daily_trades = 0
        bot.daily_losses = 0
        bot.consecutive_losses = 0
        bot.daily_realized_pnl_usdc = 0.0
        bot.active_position_meta = {}


def test_build_et_apply_aller_retour():
    _reset_counters()
    with bot.state_lock:
        bot.daily_trades = 3
        bot.daily_losses = 2
        bot.consecutive_losses = 2
        bot.daily_realized_pnl_usdc = -0.84
    state = bot._build_daily_state_dict()
    assert state["current_day"] == _today()
    assert state["daily_trades"] == 3

    _reset_counters()
    assert bot._apply_daily_state_dict(state) is True
    with bot.state_lock:
        assert bot.daily_trades == 3
        assert bot.daily_losses == 2
        assert bot.consecutive_losses == 2
        assert bot.daily_realized_pnl_usdc == -0.84


def test_apply_autre_jour_refuse_les_compteurs():
    _reset_counters()
    state = bot._build_daily_state_dict()
    state["current_day"] = "2000-01-01"
    state["daily_trades"] = 9
    assert bot._apply_daily_state_dict(state) is False
    with bot.state_lock:
        assert bot.daily_trades == 0


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


def test_restore_depuis_brainbot(monkeypatch):
    _reset_counters()
    saved = {
        "current_day": _today(),
        "daily_trades": 4,
        "daily_losses": 3,
        "consecutive_losses": 1,
        "daily_realized_pnl_usdc": -1.26,
        "active_position_meta": {},
    }
    payload = {"state": {"raw_payload": {"daily_state": saved}}}
    monkeypatch.setattr(bot, "BRAIN_URL", "https://brainbot.example/api/crypto/webhook")
    monkeypatch.setattr(bot.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(payload))
    monkeypatch.setattr(bot, "save_daily_state", lambda: None)
    bot.restore_daily_state_from_brain()
    with bot.state_lock:
        assert bot.daily_trades == 4
        assert bot.daily_losses == 3
        assert bot.daily_realized_pnl_usdc == -1.26


def test_restore_necrase_pas_un_etat_local_plus_avance(monkeypatch):
    _reset_counters()
    with bot.state_lock:
        bot.daily_trades = 10
        bot.daily_losses = 2
    saved = {"current_day": _today(), "daily_trades": 1, "daily_losses": 0}
    payload = {"state": {"raw_payload": {"daily_state": saved}}}
    monkeypatch.setattr(bot, "BRAIN_URL", "https://brainbot.example")
    monkeypatch.setattr(bot.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(payload))
    bot.restore_daily_state_from_brain()
    with bot.state_lock:
        assert bot.daily_trades == 10


def test_restore_vue_expurguee_ignoree(monkeypatch):
    _reset_counters()
    payload = {"redacted": True, "state": {}}
    monkeypatch.setattr(bot, "BRAIN_URL", "https://brainbot.example")
    monkeypatch.setattr(bot.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(payload))
    bot.restore_daily_state_from_brain()
    with bot.state_lock:
        assert bot.daily_trades == 0
