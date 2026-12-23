"""Tests fail-closed positions (bug renforcement BTC 2026-12-23 14:02).

Un snapshot positions en échec ou vide ne doit jamais laisser passer une
2e entrée sur une position existante, ni annuler ses protections.
Exchange remplacé par un double : aucun appel réseau, aucun ordre réel.
"""

import os

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "false")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import bot  # noqa: E402

SYM = "BTC-USD"


class FakeExchange:
    def __init__(self, positions=None, fail=False):
        self.positions = list(positions or [])
        self.fail = fail
        self.created = []

    def fetch_positions(self, symbols, params=None):
        if self.fail:
            raise RuntimeError("API positions indisponible")
        return [p for p in self.positions if p.get("symbol") in symbols]

    def create_order(self, *args, **kwargs):
        self.created.append((args, kwargs))
        return {"id": "1", "info": {}}


def _raw_position():
    return {
        "symbol": SYM,
        "side": "short",
        "contracts": 0.00069,
        "entryPrice": 47228.0,
        "markPrice": 47262.0,
        "notional": 32.61,
        "unrealizedPnl": -0.02,
    }


def _setup(monkeypatch, fake, meta=None):
    monkeypatch.setattr(bot, "exchange", fake)
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "HL_PRIVATE_KEY", "test-key")
    monkeypatch.setattr(bot, "HL_WALLET_ADDRESS", "0xtest")
    monkeypatch.setattr(bot, "active_position_meta", dict(meta or {}))
    monkeypatch.setattr(bot, "missing_position_confirmations", {})
    monkeypatch.setattr(bot, "copy_opened_symbols", set())
    monkeypatch.setattr(bot, "ensure_markets_loaded", lambda: None)
    monkeypatch.setattr(bot, "save_daily_state", lambda: None)
    monkeypatch.setattr(bot.time, "sleep", lambda *_a, **_k: None)


def _open(monkeypatch):
    return bot.open_position_with_side(
        symbol=SYM,
        chosen_side="short",
        amount=0.00092,
        required_margin=4.35,
        live_price=47245.0,
        eff_leverage=10,
        spot_mode=False,
        sl_dist_ratio=0.005,
        tp_dist_ratio=0.02,
        current_bar_ts=0,
        free_usdc=30.0,
        used_margin_usdc=0.0,
        total_open_positions=0,
        is_copy_trade=False,
        is_pro_trade=True,
        max_loss_usdc=0.17,
    )


def test_snapshot_exception_returns_none(monkeypatch):
    _setup(monkeypatch, FakeExchange(fail=True), meta={SYM: {"side": "short"}})
    assert bot.fetch_positions_snapshot() is None
    # Meta conservée : aucune disparition comptée sur un échec de lecture.
    assert SYM in bot.active_position_meta
    assert bot.missing_position_confirmations == {}


def test_meta_present_snapshot_empty_refuses_entry(monkeypatch):
    fake = FakeExchange(positions=[])
    _setup(monkeypatch, fake, meta={SYM: {"side": "short", "entry_price": 47228.0}})
    ok, msg, *_ = _open(monkeypatch)
    assert ok is False
    assert "mémoire" in msg
    assert fake.created == []


def test_exchange_position_present_refuses_at_recheck(monkeypatch):
    fake = FakeExchange(positions=[_raw_position()])
    _setup(monkeypatch, fake, meta={})
    ok, msg, *_ = _open(monkeypatch)
    assert ok is False
    assert "déjà ouverte sur l'exchange" in msg
    assert fake.created == []


def test_recheck_read_failure_refuses_entry(monkeypatch):
    fake = FakeExchange(fail=True)
    _setup(monkeypatch, fake, meta={})
    ok, msg, *_ = _open(monkeypatch)
    assert ok is False
    assert "fail-closed" in msg
    assert fake.created == []


def test_missing_symbol_protections_kept_until_confirmations(monkeypatch):
    fake = FakeExchange(positions=[])
    _setup(monkeypatch, fake, meta={SYM: {"side": "short", "entry_price": 47228.0}})
    cancelled = []
    monkeypatch.setattr(bot, "cancel_open_orders_for_symbol", lambda s: cancelled.append(s) or True)
    monkeypatch.setattr(bot, "sync_external_closures", lambda syms: None)

    # 1er et 2e snapshots vides : meta + protections conservées.
    for expected in (1, 2):
        snap = bot.fetch_positions_snapshot()
        assert snap == {}
        assert SYM in bot.active_position_meta
        assert bot.missing_position_confirmations[SYM] == expected
        assert cancelled == []

    # 3e snapshot vide consécutif : disparition confirmée, annulation.
    snap = bot.fetch_positions_snapshot()
    assert snap == {}
    assert SYM not in bot.active_position_meta
    assert cancelled == [SYM]
    assert bot.missing_position_confirmations == {}


def test_missing_counter_resets_when_position_reappears(monkeypatch):
    fake = FakeExchange(positions=[])
    _setup(monkeypatch, fake, meta={SYM: {"side": "short", "entry_price": 47228.0}})
    monkeypatch.setattr(bot, "cancel_open_orders_for_symbol", lambda s: True)
    monkeypatch.setattr(bot, "sync_external_closures", lambda syms: None)

    bot.fetch_positions_snapshot()
    assert bot.missing_position_confirmations[SYM] == 1

    fake.positions = [_raw_position()]
    snap = bot.fetch_positions_snapshot()
    assert SYM in snap
    assert bot.missing_position_confirmations == {}
    assert SYM in bot.active_position_meta
