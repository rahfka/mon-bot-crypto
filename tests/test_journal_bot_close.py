"""Régressions journal des trades (défauts du 2026-12-17).

Défaut A : un trade pro fermé par le bot (close_position) n'était ni
journalisé ni marqué vu ; sync_external_closures ré-agrégeait son fill
au trade suivant (le gagnant de 15h29 sommé au perdant de 15h31,
journal à -0,33R au lieu de -1,06R) et le PnL jour comptait le gagnant
deux fois.

Défaut B : entry_bar_ts (déjà en ms) était multiplié par 1000, donc
les frais d'entrée et le funding du journal valaient toujours 0.
"""

import bot

SYM = "BTC-USD"
ENTRY1_MS = 1_700_000_000_000
ENTRY2_MS = ENTRY1_MS + 3_600_000


class _FakeExchange:
    def __init__(self):
        self.trades = []
        self.funding = []
        self.orders = []

    def fetch_my_trades(self, symbol, since=None, limit=None, params=None):
        out = [t for t in self.trades if since is None or int(t.get("timestamp") or 0) >= int(since)]
        if limit:
            out = out[-int(limit):]
        return out

    def fetch_funding_history(self, symbol, since=None, limit=None):
        return [e for e in self.funding if since is None or int(e.get("timestamp") or 0) >= int(since)]

    def create_order(self, symbol, order_type, side, amount, price, params=None):
        self.orders.append((symbol, order_type, side, amount, price))
        return {"id": "order-1"}


def _fill(tid, ts, direction, closed_pnl=None, fee=0.0):
    tr = {"id": tid, "timestamp": ts, "info": {"dir": direction}, "fee": {"cost": fee}}
    if closed_pnl is not None:
        tr["info"]["closedPnl"] = closed_pnl
    return tr


def _pro_meta(entry_ms, peak_r=0.0):
    return {
        "source": "pro",
        "side": "short",
        "entry_price": 90000.0,
        "entry_bar_ts": entry_ms,
        "pro_risk_usdc": 0.17,
        "pro_peak_r": peak_r,
    }


def _setup(monkeypatch, exchange):
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "HL_PRIVATE_KEY", "test-key")
    monkeypatch.setattr(bot, "HL_WALLET_ADDRESS", "0x0000000000000000000000000000000000000001")
    monkeypatch.setattr(bot, "exchange", exchange)
    monkeypatch.setattr(
        bot,
        "call_with_429_retry",
        lambda fn, *a, **k: fn(*a, **{kk: vv for kk, vv in k.items() if kk not in ("max_retries", "base_delay")}),
    )
    monkeypatch.setattr(bot, "cancel_open_orders_for_symbol", lambda symbol: True)
    monkeypatch.setattr(bot, "log_event", lambda *a, **k: None)
    monkeypatch.setattr(bot, "send_telegram_message", lambda *a, **k: None)
    monkeypatch.setattr(bot, "envoyer_au_cerveau", lambda *a, **k: None)
    monkeypatch.setattr(bot, "append_trade_to_csv", lambda **k: None)
    monkeypatch.setattr(bot, "save_daily_state", lambda: None)
    monkeypatch.setattr(bot, "trade_journal", [])
    monkeypatch.setattr(bot, "seen_trade_ids", set())
    monkeypatch.setattr(bot, "active_position_meta", {})
    monkeypatch.setattr(bot, "_journal_pending_meta", {})
    monkeypatch.setattr(bot, "daily_realized_pnl_usdc", 0.0)
    monkeypatch.setattr(bot, "daily_losses", 0)
    monkeypatch.setattr(bot, "consecutive_losses", 0)
    monkeypatch.setattr(bot, "pro_rearm_state", {})
    monkeypatch.setattr(bot, "stopped_copy_positions", [])
    monkeypatch.setattr(bot, "copy_opened_symbols", set())
    monkeypatch.setattr(bot, "last_trade_bar_ts", {SYM: None})
    monkeypatch.setattr(bot, "last_closed_side", {SYM: None})
    monkeypatch.setattr(bot, "last_close_epoch_sec", {SYM: 0.0})
    monkeypatch.setattr(bot, "loop_start_ts_ms", ENTRY1_MS)


def test_cloture_pro_par_le_bot_journalisee_et_non_reagregee(monkeypatch):
    """Scénario du 2026-12-17 : gagnant fermé par le bot, puis perdant
    fermé par le stop exchange -> deux lignes de journal distinctes."""
    exchange = _FakeExchange()
    _setup(monkeypatch, exchange)

    # Trade 1 (gagnant) : fermé par le bot. closedPnl 0,15 - frais
    # clôture 0,02 - frais entrée 0,01 = +0,12 net.
    exchange.trades = [
        _fill("open1", ENTRY1_MS, "Open Short", fee=0.01),
        _fill("close1", ENTRY1_MS + 900_000, "Close Short", closed_pnl=0.15, fee=0.02),
    ]
    bot.active_position_meta[SYM] = _pro_meta(ENTRY1_MS, peak_r=1.2)

    calls = {"n": 0}

    def fake_get_open_position(symbol, current_price=None, snapshot=None, leverage=1):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"side": "short", "contracts": 0.001, "entry_price": 90000.0, "notional": 90.0}
        return None

    monkeypatch.setattr(bot, "get_open_position", fake_get_open_position)

    pos = {"side": "short", "contracts": 0.001, "entry_price": 90000.0, "notional": 90.0}
    bot.close_position(SYM, pos, "Sortie BE pro (pic 1.20R)", 89800.0, 0.001, 0.14, ENTRY1_MS + 900_000)

    assert len(bot.trade_journal) == 1
    line1 = bot.trade_journal[0]
    assert line1["source"] == "pro"
    assert abs(line1["net_usdc"] - 0.12) < 1e-9
    assert abs(line1["entry_fees_usdc"] - 0.01) < 1e-9
    assert abs(line1["risk_usdc"] - 0.17) < 1e-9
    assert abs(line1["r_multiple"] - round(0.12 / 0.17, 3)) < 1e-9
    assert line1["exit_reason"] == "BE"
    assert "close1" in bot.seen_trade_ids
    assert abs(bot.daily_realized_pnl_usdc - 0.12) < 1e-9
    assert bot.daily_losses == 0

    # Trade 2 (perdant) : fermé par le stop exchange, journalisé par la
    # sync. closedPnl -0,156 - frais clôture 0,01 - frais entrée 0,01
    # = -0,176 net. Le fill close1 ne doit pas être ré-agrégé.
    exchange.trades += [
        _fill("open2", ENTRY2_MS, "Open Short", fee=0.01),
        _fill("close2", ENTRY2_MS + 900_000, "Close Short", closed_pnl=-0.156, fee=0.01),
    ]
    bot._journal_pending_meta[SYM] = _pro_meta(ENTRY2_MS, peak_r=0.3)
    bot.sync_external_closures([SYM])

    assert len(bot.trade_journal) == 2
    line2 = bot.trade_journal[1]
    assert abs(line2["net_usdc"] - (-0.176)) < 1e-9
    assert abs(line2["r_multiple"] - round(-0.176 / 0.17, 3)) < 1e-9
    assert line2["exit_reason"] == "SL"
    # PnL jour compté une seule fois par trade : 0,12 - 0,176.
    assert abs(bot.daily_realized_pnl_usdc - (-0.056)) < 1e-9
    assert bot.daily_losses == 1
    assert bot.consecutive_losses == 1
    assert SYM in bot.pro_rearm_state


def test_ts_to_ms_unites():
    assert bot._ts_to_ms(ENTRY1_MS) == ENTRY1_MS
    assert bot._ts_to_ms(ENTRY1_MS // 1000) == ENTRY1_MS
    assert bot._ts_to_ms(0) == 0
    assert bot._ts_to_ms(None) == 0


def test_sync_frais_entree_et_funding_avec_entry_bar_ts_en_ms(monkeypatch):
    """entry_bar_ts en ms : les frais d'entrée et le funding doivent
    entrer dans le net journalisé (avant le correctif : toujours 0)."""
    exchange = _FakeExchange()
    _setup(monkeypatch, exchange)
    exchange.trades = [
        _fill("open1", ENTRY1_MS, "Open Short", fee=0.03),
        _fill("close1", ENTRY1_MS + 900_000, "Close Short", closed_pnl=-0.15, fee=0.02),
    ]
    exchange.funding = [{"timestamp": ENTRY1_MS + 600_000, "info": {"usdc": "-0.002"}}]
    bot._journal_pending_meta[SYM] = _pro_meta(ENTRY1_MS, peak_r=0.2)

    bot.sync_external_closures([SYM])

    assert len(bot.trade_journal) == 1
    line = bot.trade_journal[0]
    assert abs(line["entry_fees_usdc"] - 0.03) < 1e-9
    assert abs(line["funding_usdc"] - (-0.002)) < 1e-9
    # -0,15 - 0,02 (clôture) - 0,03 (entrée) - 0,002 (funding) = -0,202.
    assert abs(line["net_usdc"] - (-0.202)) < 1e-9


def test_cloture_copy_par_le_bot_inchangee(monkeypatch):
    """Le chemin copy ne doit pas changer : pas de journalisation par
    close_position, comptage unique sur le net réel récupéré."""
    exchange = _FakeExchange()
    _setup(monkeypatch, exchange)
    exchange.trades = [
        _fill("open1", ENTRY1_MS, "Open Long", fee=0.01),
        _fill("close1", ENTRY1_MS + 900_000, "Close Long", closed_pnl=0.20, fee=0.02),
    ]
    bot.active_position_meta[SYM] = {
        "source": "copy",
        "side": "long",
        "entry_price": 90000.0,
        "entry_bar_ts": ENTRY1_MS,
        "copy_risk_usdc": 0.17,
    }

    calls = {"n": 0}

    def fake_get_open_position(symbol, current_price=None, snapshot=None, leverage=1):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"side": "long", "contracts": 0.001, "entry_price": 90000.0, "notional": 90.0}
        return None

    monkeypatch.setattr(bot, "get_open_position", fake_get_open_position)

    pos = {"side": "long", "contracts": 0.001, "entry_price": 90000.0, "notional": 90.0}
    bot.close_position(SYM, pos, "Sortie copy", 90200.0, 0.001, 0.19, ENTRY1_MS + 900_000)

    assert bot.trade_journal == []
    # Net réel 0,20 - 0,02, sans déduction des frais d'entrée (inchangé).
    assert abs(bot.daily_realized_pnl_usdc - 0.18) < 1e-9
    assert bot.daily_losses == 0
