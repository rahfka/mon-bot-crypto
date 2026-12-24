"""Tests OCO pré-ouverture US (variante B-large, réel derrière env).

Exchange remplacé par un double : aucun appel réseau, aucun ordre réel.
Horaires : mercredi 2026-12-23, ouverture 9:30 NY = 14:30 UTC = 15:30 Paris.
"""

import os
from datetime import datetime, timezone

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "false")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import pandas as pd  # noqa: E402

import bot  # noqa: E402
import us_open_oco  # noqa: E402

SYM = "BTC-USD"
OPEN_UTC = pd.Timestamp("2026-12-23 14:30:05", tz="UTC")


# --- Logique pure -----------------------------------------------------------

def test_schedule_winter_paris_1530():
    w = us_open_oco.session_window(datetime(2026, 12, 23, 14, 30, tzinfo=timezone.utc))
    assert w["is_weekday"] is True
    assert w["in_placement_window"] is True
    assert w["open_utc"].hour == 14 and w["open_utc"].minute == 30
    assert w["expiry_utc"].hour == 15 and w["expiry_utc"].minute == 30
    assert w["exit_utc"].hour == 16 and w["exit_utc"].minute == 30


def test_schedule_summer_dst_ny_conversion():
    # Été : 9:30 EDT = 13:30 UTC = 15:30 Paris aussi (DST des deux côtés).
    w = us_open_oco.session_window(datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc))
    assert w["in_placement_window"] is True
    assert w["open_utc"].hour == 13


def test_schedule_weekend():
    # Samedi 2026-12-26.
    w = us_open_oco.session_window(datetime(2026, 12, 26, 14, 30, tzinfo=timezone.utc))
    assert w["is_weekday"] is False


def _candles(n=60, high=47000.0, low=46500.0):
    start_ms = int(datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
    return [[start_ms + i * 60_000, 46800.0, high, low, 46800.0, 1.0] for i in range(n)]


def test_range_from_candles_complete_and_incomplete():
    w = us_open_oco.session_window(OPEN_UTC)
    rng = us_open_oco.range_from_candles(_candles(), w["range_start_utc"], w["open_utc"])
    assert rng["range_high"] == 47000.0 and rng["range_low"] == 46500.0
    assert us_open_oco.range_from_candles(_candles(30), w["range_start_utc"], w["open_utc"]) is None
    assert us_open_oco.range_from_candles([], w["range_start_utc"], w["open_utc"]) is None


def test_side_levels_opposite_stop_tp2r_and_floor():
    long_lv = us_open_oco.side_levels("long", 47000.0, 46500.0)
    assert abs(long_lv["trigger"] - 47023.5) < 0.01
    assert long_lv["stop"] == 46500.0
    assert abs(long_lv["tp"] - (long_lv["trigger"] + 2 * long_lv["risk_dist"])) < 0.01
    short_lv = us_open_oco.side_levels("short", 47000.0, 46500.0)
    assert abs(short_lv["trigger"] - 46476.75) < 0.01
    assert short_lv["stop"] == 47000.0
    # Range minuscule : plancher 0,35 %.
    tight = us_open_oco.side_levels("long", 47010.0, 46990.0)
    assert abs(tight["stop_pct"] - 0.35) < 1e-9
    assert tight["stop"] < 46990.0


def test_sizing_risk_half_pct_cap_and_minimum():
    plan = us_open_oco.build_plan(47000.0, 46500.0, equity_usdc=34.0, free_usdc=34.0, leverage=10)
    assert plan["ok"] is True
    for side in ("long", "short"):
        assert abs(plan["sides"][side]["risk_usdc"] - 0.17) < 0.001
        assert plan["sides"][side]["notional"] <= 150.0
    # Plafond notionnel : gros capital, range serré.
    capped = us_open_oco.build_plan(47010.0, 46990.0, equity_usdc=100000.0, free_usdc=100000.0, leverage=10)
    assert capped["sides"]["long"]["notional"] == 150.0
    # Notionnel de risque sous le minimum exchange : refus, pas d'augmentation du risque.
    tiny = us_open_oco.build_plan(47000.0, 40000.0, equity_usdc=34.0, free_usdc=34.0, leverage=10)
    assert tiny["ok"] is False


def test_client_order_id_roundtrip():
    cloid = us_open_oco.client_order_id("2026-12-24", "long")
    assert len(cloid) == 34 and cloid.startswith("0x")
    assert us_open_oco.parse_client_order_id(cloid) == {"date_ny": "2026-12-24", "side": "long"}
    assert us_open_oco.parse_client_order_id("0x1234") is None
    assert us_open_oco.parse_client_order_id("") is None


# --- Intégration bot (fake exchange) ----------------------------------------

class FakeExchange:
    def __init__(self):
        self.positions = []
        self.open_orders = []
        self.created = []
        self.cancelled = []
        self.fail_positions = False
        self.markets = {SYM: {}}
        self._next_id = 100

    def fetch_positions(self, symbols, params=None):
        if self.fail_positions:
            raise RuntimeError("API positions indisponible")
        return [p for p in self.positions if p.get("symbol") in symbols]

    def fetch_open_orders(self, symbol, params=None):
        return [o for o in self.open_orders if o.get("symbol") == symbol]

    def create_order(self, symbol, otype, side, amount, price=None, params=None):
        params = params or {}
        self._next_id += 1
        oid = str(self._next_id)
        self.created.append({
            "id": oid, "symbol": symbol, "type": otype, "side": side,
            "amount": amount, "price": price, "params": dict(params),
        })
        if otype == "market" and params.get("reduceOnly") and not params.get("triggerPrice"):
            # Clôture market immédiate : la position disparaît.
            # (market + triggerPrice = SL trigger market au repos)
            self.positions = []
            return {"id": oid, "info": {}, "filled": amount, "average": price}
        trig = params.get("triggerPrice") or price or 0.0
        order = {
            "id": oid, "symbol": symbol, "type": otype, "side": side,
            "amount": amount, "price": price, "triggerPrice": trig,
            "info": {"cloid": params.get("clientOrderId") or ""},
        }
        self.open_orders.append(order)
        return {"id": oid, "info": {}}

    def cancel_order(self, oid, symbol, params=None):
        self.cancelled.append(str(oid))
        self.open_orders = [o for o in self.open_orders if str(o.get("id")) != str(oid)]
        return {"id": oid}

    def fetch_my_trades(self, symbol, since=None, limit=5, params=None):
        return []


def _setup(monkeypatch, fake, enabled=True, price=46800.0):
    monkeypatch.setattr(bot, "exchange", fake)
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "HL_PRIVATE_KEY", "test-key")
    monkeypatch.setattr(bot, "HL_WALLET_ADDRESS", "0xtest")
    monkeypatch.setattr(bot, "US_OPEN_OCO_ENABLED", enabled)
    monkeypatch.setattr(bot, "active_position_meta", {})
    monkeypatch.setattr(bot, "us_open_oco_state", {})
    monkeypatch.setattr(bot, "us_open_oco_journal", [])
    monkeypatch.setattr(bot, "trade_journal", [])
    monkeypatch.setattr(bot, "daily_trades", 0)
    monkeypatch.setattr(bot, "BRAIN_URL", "")
    monkeypatch.setattr(bot, "ensure_markets_loaded", lambda: None)
    monkeypatch.setattr(bot, "save_daily_state", lambda: None)
    monkeypatch.setattr(bot, "send_telegram_message", lambda *_a, **_k: None)
    monkeypatch.setattr(bot, "set_initial_leverage", lambda *_a, **_k: True)
    monkeypatch.setattr(bot, "get_current_price", lambda *_a, **_k: price)
    monkeypatch.setattr(bot, "_fetch_ohlcv_safe", lambda *_a, **_k: _candles())
    monkeypatch.setattr(bot, "append_trade_to_csv", lambda **_k: None)
    monkeypatch.setattr(bot.time, "sleep", lambda *_a, **_k: None)


def _cycle(now=OPEN_UTC, snapshot=None, total=0, daily_stop=False):
    return bot.execute_us_open_oco_cycle(
        now_utc=now, equity_ref=34.0, free_usdc=34.0, used_margin_usdc=0.0,
        positions_snapshot={} if snapshot is None else snapshot,
        total_open_positions=total, daily_stop_active=daily_stop,
    )


def test_placement_two_stop_orders_and_no_double(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle()
    assert bot.us_open_oco_state["status"] == "pending"
    entries = [c for c in fake.created if c["params"].get("triggerPrice")]
    assert len(entries) == 2
    by_side = {c["side"]: c for c in entries}
    assert by_side["buy"]["params"]["reduceOnly"] is False
    assert abs(by_side["buy"]["params"]["triggerPrice"] - 47023.5) < 1.0
    assert abs(by_side["sell"]["params"]["triggerPrice"] - 46476.75) < 1.0
    assert us_open_oco.parse_client_order_id(by_side["buy"]["params"]["clientOrderId"])["side"] == "long"
    # Deuxième cycle le même jour : aucune double pose.
    _cycle(now=pd.Timestamp("2026-12-23 14:31:00", tz="UTC"))
    assert len([c for c in fake.created if c["params"].get("triggerPrice")]) == 2


def test_disabled_by_default_no_orders(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake, enabled=False)
    _cycle()
    assert fake.created == []
    assert bot.us_open_oco_state == {}


def test_weekend_no_placement(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle(now=pd.Timestamp("2026-12-26 14:30:05", tz="UTC"))  # samedi
    assert fake.created == []


def test_snapshot_failure_no_placement(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    bot.execute_us_open_oco_cycle(
        now_utc=OPEN_UTC, equity_ref=34.0, free_usdc=34.0, used_margin_usdc=0.0,
        positions_snapshot=None, total_open_positions=1, daily_stop_active=False,
    )
    assert fake.created == []


def test_recheck_failure_no_placement(monkeypatch):
    fake = FakeExchange()
    fake.fail_positions = True
    _setup(monkeypatch, fake)
    _cycle()
    assert fake.created == []


def test_position_already_open_skips_day(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    snap = {SYM: {"side": "long", "contracts": 0.001, "entry_price": 46800.0, "notional": 46.8}}
    _cycle(snapshot=snap, total=1)
    assert fake.created == []
    assert bot.us_open_oco_state["status"] == "skipped"


def test_breakout_already_started_skips(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake, price=47100.0)  # au-dessus du range
    _cycle()
    assert fake.created == []
    assert bot.us_open_oco_state["status"] == "skipped"


def test_unknown_open_order_skips(monkeypatch):
    fake = FakeExchange()
    fake.open_orders = [{"id": "7", "symbol": SYM, "type": "limit", "side": "buy",
                         "amount": 0.001, "price": 46000.0, "info": {}}]
    _setup(monkeypatch, fake)
    _cycle()
    assert fake.created == []
    assert bot.us_open_oco_state["status"] == "skipped"


def test_adoption_after_restart_no_double(monkeypatch):
    fake = FakeExchange()
    for side, trig in (("long", 47023.5), ("short", 46476.75)):
        fake.open_orders.append({
            "id": f"5{side}", "symbol": SYM, "type": "market",
            "side": "buy" if side == "long" else "sell", "amount": 0.00032,
            "price": trig, "triggerPrice": trig,
            "info": {"cloid": us_open_oco.client_order_id("2026-12-23", side)},
        })
    _setup(monkeypatch, fake)
    _cycle()
    assert fake.created == []
    assert bot.us_open_oco_state["status"] == "pending"
    assert bot.us_open_oco_state["adopted_after_restart"] is True


def test_exclusion_other_engines_blocked_while_pending(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle()
    assert bot.us_open_oco_state["status"] == "pending"
    ok, msg, *_ = bot.open_position_with_side(
        symbol=SYM, chosen_side="long", amount=0.001, required_margin=5.0,
        live_price=46800.0, eff_leverage=10, spot_mode=False,
        sl_dist_ratio=0.005, tp_dist_ratio=0.02, current_bar_ts=0,
        free_usdc=34.0, used_margin_usdc=0.0, total_open_positions=0,
        is_copy_trade=False, is_pro_trade=True, max_loss_usdc=0.17,
    )
    assert ok is False
    assert "OCO" in msg


def _place_and_trigger_long(monkeypatch, fake):
    _setup(monkeypatch, fake)
    _cycle()
    state = bot.us_open_oco_state
    amount = state["sides"]["long"]["amount"]
    # Le côté long a déclenché : son ordre a disparu, position ouverte.
    long_oid = str(state["sides"]["long"]["order_id"])
    fake.open_orders = [o for o in fake.open_orders if str(o.get("id")) != long_oid]
    raw = {"symbol": SYM, "side": "long", "contracts": amount,
           "entryPrice": 47040.0, "markPrice": 47040.0,
           "notional": amount * 47040.0, "unrealizedPnl": 0.0}
    fake.positions = [raw]
    snap = {SYM: {"side": "long", "contracts": amount, "entry_price": 47040.0,
                  "notional": amount * 47040.0, "unrealized_pnl": 0.0}}
    _cycle(now=pd.Timestamp("2026-12-23 14:40:00", tz="UTC"), snapshot=snap, total=1)
    return state, amount, snap


def test_trigger_cancels_other_and_places_protections(monkeypatch):
    fake = FakeExchange()
    state, amount, _snap = _place_and_trigger_long(monkeypatch, fake)
    assert bot.us_open_oco_state["status"] == "open"
    assert bot.us_open_oco_state["triggered_side"] == "long"
    assert str(state["sides"]["short"]["order_id"]) in fake.cancelled
    meta = bot.active_position_meta[SYM]
    assert meta["source"] == "us_open_oco"
    assert meta["initial_sl_price"] == 46500.0
    assert meta["tp_price"] > 47023.5
    assert abs(meta["oco_risk_usdc"] - 0.17) < 0.01
    assert bot.daily_trades == 1
    # Protections posées sur l'exchange (SL trigger + TP limite reduce-only).
    prot = [c for c in fake.created if c["params"].get("reduceOnly")]
    assert len(prot) >= 2
    events = [e["event"] for e in bot.us_open_oco_journal]
    assert "placed" in events and "triggered" in events


def test_expiry_cancels_both(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle()
    assert len(fake.open_orders) == 2
    _cycle(now=pd.Timestamp("2026-12-23 15:30:05", tz="UTC"))  # 10:30 NY
    assert bot.us_open_oco_state["status"] == "expired"
    assert fake.open_orders == []


def test_time_exit_1730_paris(monkeypatch):
    fake = FakeExchange()
    _state, amount, snap = _place_and_trigger_long(monkeypatch, fake)
    monkeypatch.setattr(bot, "get_current_price", lambda *_a, **_k: 47500.0)
    _cycle(now=pd.Timestamp("2026-12-23 16:30:05", tz="UTC"), snapshot=snap, total=1)
    assert bot.us_open_oco_state["status"] == "closed"
    assert fake.positions == []
    rows = [r for r in bot.trade_journal if r.get("source") == "us_open_oco"]
    assert rows and rows[-1]["exit_reason"] == "OCO_TIME_EXIT"
    assert rows[-1]["r_multiple"] > 0


def test_snapshot_failure_pending_one_order_missing_cancels_survivor(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle()
    state = bot.us_open_oco_state
    long_oid = str(state["sides"]["long"]["order_id"])
    fake.open_orders = [o for o in fake.open_orders if str(o.get("id")) != long_oid]
    bot.execute_us_open_oco_cycle(
        now_utc=pd.Timestamp("2026-12-23 14:40:00", tz="UTC"),
        equity_ref=34.0, free_usdc=34.0, used_margin_usdc=0.0,
        positions_snapshot=None, total_open_positions=1, daily_stop_active=False,
    )
    assert bot.us_open_oco_state["status"] == "triggered_unknown"
    assert fake.open_orders == []


def test_state_persistence_roundtrip(monkeypatch):
    fake = FakeExchange()
    _setup(monkeypatch, fake)
    _cycle()
    saved = bot._build_daily_state_dict()
    assert saved["us_open_oco_state"]["status"] == "pending"
    assert saved["us_open_oco_journal"]
    monkeypatch.setattr(bot, "us_open_oco_state", {})
    monkeypatch.setattr(bot, "us_open_oco_journal", [])
    bot._apply_daily_state_dict(saved)
    assert bot.us_open_oco_state["status"] == "pending"
    assert bot.us_open_oco_state["date_ny"] == "2026-12-23"
    assert bot.us_open_oco_journal
