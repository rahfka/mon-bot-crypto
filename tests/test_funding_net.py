"""Tests du PnL net complet (frais d'ouverture + funding)."""

import bot


def test_net_pnl_with_costs():
    # closedPnl - frais clôture = 1.00 ; entrée 0.05 ; funding payé -0.02.
    assert abs(bot.net_pnl_with_costs(1.00, 0.05, -0.02) - 0.93) < 1e-9
    # Funding reçu positif.
    assert abs(bot.net_pnl_with_costs(-0.35, 0.03, 0.01) - (-0.37)) < 1e-9
    assert bot.net_pnl_with_costs(0.5, 0.0, 0.0) == 0.5


class _FakeExchange:
    def fetch_funding_history(self, symbol, since=None, limit=None):
        return [
            {"info": {"usdc": "-0.012"}},
            {"info": {"usdc": "0.004"}},
            {"amount": -0.001},
        ]

    def fetch_my_trades(self, symbol, since=None, limit=None):
        return [
            {"timestamp": 1_000_000, "info": {"dir": "Open Long"}, "fee": {"cost": 0.03}},
            {"timestamp": 1_100_000, "info": {"dir": "Close Long"}, "fee": {"cost": 0.03}},
            {"timestamp": 5_000_000, "info": {"dir": "Open Long"}, "fee": {"cost": 0.03}},
        ]


def test_funding_et_frais_entree(monkeypatch):
    monkeypatch.setattr(bot, "exchange", _FakeExchange())
    monkeypatch.setattr(bot, "call_with_429_retry", lambda fn, *a, **k: fn(*a, **{kk: vv for kk, vv in k.items() if kk not in ("max_retries", "base_delay")}))
    assert abs(bot._funding_net_since("BTC/USDC:USDC", 900_000) - (-0.009)) < 1e-9
    # Seul le fill d'ouverture dans la fenêtre compte.
    assert abs(bot._entry_fees_since("BTC/USDC:USDC", 900_000, 2_000_000) - 0.03) < 1e-9
