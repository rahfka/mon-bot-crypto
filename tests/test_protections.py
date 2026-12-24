"""Tests des protections fail-safe (PR P0 Protections).

L'exchange est remplacé par un double : aucun appel réseau, aucun ordre réel.
"""

import os

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "false")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import bot  # noqa: E402


class FakeExchange:
    """Double d'exchange minimal pour les protections."""

    def __init__(self, sl_succeeds=True, open_orders=None):
        self.sl_succeeds = sl_succeeds
        self.open_orders = list(open_orders or [])
        self.created = []
        self.cancelled = []
        self._next_id = 100

    def create_order(self, symbol, otype, side, amount, price=None, params=None):
        params = params or {}
        is_sl = bool(params.get("stopLossPrice"))  # SL = trigger market ccxt
        if is_sl and not self.sl_succeeds:
            raise RuntimeError("SL rejeté par l'exchange")
        self._next_id += 1
        oid = str(self._next_id)
        trig = params.get("triggerPrice") or price or 0.0
        order = {"id": oid, "symbol": symbol, "type": otype, "triggerPrice": trig, "info": {}}
        self.created.append(order)
        self.open_orders.append(order)
        return {"id": oid, "info": {}}

    def fetch_open_orders(self, symbol, params=None):
        return list(self.open_orders)

    def cancel_order(self, oid, symbol, params=None):
        self.cancelled.append(str(oid))
        self.open_orders = [o for o in self.open_orders if str(o.get("id")) != str(oid)]
        return {"id": oid}


def _setup(monkeypatch, fake):
    monkeypatch.setattr(bot, "exchange", fake)
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "PLACE_EXCHANGE_SL_TP", True)
    monkeypatch.setattr(bot, "PROTECTION_VERIFY_RETRIES", 1)
    monkeypatch.setattr(bot.time, "sleep", lambda *_a, **_k: None)


def test_interpret_fill_never_assumes():
    assert bot.interpret_fill(2.5, 0.0) == (2.5, True)
    assert bot.interpret_fill(0.0, 1.5) == (1.5, True)
    assert bot.interpret_fill(0.0, 0.0) == (0.0, False)


def test_sl_confirmed_when_order_visible(monkeypatch):
    fake = FakeExchange(sl_succeeds=True)
    _setup(monkeypatch, fake)
    checked = bot.place_protection_orders_checked("BTC/USDC:USDC", "long", 0.01, 90000.0, 95000.0, False)
    assert checked["sl_ok"] is True
    assert checked["sl_order_id"] is not None


def test_sl_unconfirmed_when_exchange_rejects(monkeypatch):
    fake = FakeExchange(sl_succeeds=False)
    _setup(monkeypatch, fake)
    checked = bot.place_protection_orders_checked("BTC/USDC:USDC", "long", 0.01, 90000.0, 95000.0, False)
    assert checked["sl_ok"] is False


def test_trailing_sync_keeps_old_protection_when_new_sl_fails(monkeypatch):
    old = {"id": "42", "symbol": "BTC/USDC:USDC", "type": "stopLoss", "triggerPrice": 89000.0, "info": {}}
    fake = FakeExchange(sl_succeeds=False, open_orders=[old])
    _setup(monkeypatch, fake)
    ok = bot.sync_trailing_sl_on_exchange("BTC/USDC:USDC", "long", 0.01, 90500.0, 95000.0, False)
    assert ok is False
    # L'ancien SL n'a pas été annulé : pas de trou de protection
    assert fake.cancelled == []
    assert any(str(o.get("id")) == "42" for o in fake.open_orders)


def test_trailing_sync_replaces_old_after_new_confirmed(monkeypatch):
    old = {"id": "42", "symbol": "BTC/USDC:USDC", "type": "stopLoss", "triggerPrice": 89000.0, "info": {}}
    fake = FakeExchange(sl_succeeds=True, open_orders=[old])
    _setup(monkeypatch, fake)
    ok = bot.sync_trailing_sl_on_exchange("BTC/USDC:USDC", "long", 0.01, 90500.0, 95000.0, False)
    assert ok is True
    assert "42" in fake.cancelled


def test_ensure_position_protected_replaces_sl(monkeypatch):
    fake = FakeExchange(sl_succeeds=True)
    _setup(monkeypatch, fake)
    monkeypatch.setattr(bot, "active_position_meta", {"BTC/USDC:USDC": {"initial_sl_price": 90000.0, "tp_price": 95000.0}})
    pos = {"side": "long", "contracts": 0.01, "entry_price": 92000.0}
    assert bot.ensure_position_protected("BTC/USDC:USDC", pos) is True
    assert fake.created, "un ordre de protection doit avoir été créé"


def test_protection_defaults():
    assert bot.REQUIRE_EXCHANGE_SL is True


def test_sl_is_market_trigger_not_stop_limit(monkeypatch):
    """Incident 24/12/2026 : type stopLoss/stop = stop-limit au trigger,
    traversé sans clôture. Le SL doit partir en type market + slippage."""
    fake = FakeExchange(sl_succeeds=True)
    _setup(monkeypatch, fake)
    checked = bot.place_protection_orders_checked("BTC/USDC:USDC", "short", 0.00041, 48719.0, 47444.0, False)
    assert checked["sl_ok"] is True
    sl_orders = [o for o in fake.created if o["triggerPrice"] == 48719.0]
    assert sl_orders and all(o["type"] == "market" for o in sl_orders)


def test_verify_rejects_stop_limit_and_foreign_order(monkeypatch):
    stop_limit = {"id": "7", "symbol": "BTC/USDC:USDC", "triggerPrice": 48719.0,
                  "info": {"orderType": "Stop Limit", "triggerPx": "48719", "limitPx": "48719"}}
    other_entry = {"id": "8", "symbol": "BTC/USDC:USDC", "triggerPrice": 48743.0,
                   "info": {"orderType": "Stop Market", "triggerPx": "48743"}}
    fake = FakeExchange(open_orders=[stop_limit, other_entry])
    _setup(monkeypatch, fake)
    # Stop-limit refusé même avec le bon id et le bon trigger
    assert bot.verify_protection_order("BTC/USDC:USDC", "7", 48719.0) is False
    # Pas de validation par proximité : l'ordre d'entrée opposé (0,05 %)
    # ne doit pas tenir lieu de SL
    assert bot.verify_protection_order("BTC/USDC:USDC", "999", 48719.0) is False
    assert bot.verify_protection_order("BTC/USDC:USDC", None, 48719.0) is False
