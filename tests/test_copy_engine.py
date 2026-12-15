"""Tests du copy-trading fidèle (PR P0 Copy fidèle).

Fonctions pures et calculs uniquement : aucun ordre, aucun appel réseau
(fetch_wallet_state est remplacé par un double dans les tests).
"""

import os

os.environ.setdefault("RUN_BOT_LOOP", "false")
os.environ.setdefault("DRY_RUN", "true")
os.environ.setdefault("DASHBOARD_TOKEN", "test-token-1234567890")

import copy_engine  # noqa: E402


def test_normalize_coin():
    assert copy_engine.normalize_coin("xyz:GOLD") == "GOLD"
    assert copy_engine.normalize_coin("PAXG") == "PAXG"
    assert copy_engine.normalize_coin("") == ""


def test_select_copy_position_picks_largest_notional(monkeypatch):
    monkeypatch.setattr(copy_engine, "is_weekend_utc", lambda now=None: False)
    positions = [
        {"coin": "PAXG", "side": "long", "notional": 500.0},
        {"coin": "XYZ:GOLD", "side": "short", "notional": 5000.0},
        {"coin": "BTC", "side": "long", "notional": 99999.0},
    ]
    picked = copy_engine.select_copy_position(positions)
    assert picked["coin"] == "XYZ:GOLD"


def test_entry_deviation_pct():
    assert copy_engine.entry_deviation_pct(101.0, 100.0) == 1.0
    assert copy_engine.entry_deviation_pct(99.5, 100.0) == 0.5
    assert copy_engine.entry_deviation_pct(0.0, 100.0) is None
    assert copy_engine.entry_deviation_pct(100.0, 0.0) is None


def test_compute_risk_notional():
    # 1 % de risque sur 100 USDC avec un stop à 0,5 % -> 200 USDC de notionnel
    assert copy_engine.compute_risk_notional(100.0, 1.0, 0.5) == 200.0
    # Plafond respecté
    assert copy_engine.compute_risk_notional(100.0, 1.0, 0.5, max_notional=150.0) == 150.0
    # Entrées invalides
    assert copy_engine.compute_risk_notional(0.0, 1.0, 0.5) == 0.0
    assert copy_engine.compute_risk_notional(100.0, 0.0, 0.5) == 0.0
    assert copy_engine.compute_risk_notional(100.0, 1.0, 0.0) == 0.0


def test_exit_confirmation_step():
    # Trader toujours là : compteur remis à zéro, pas de sortie
    assert copy_engine.exit_confirmation_step(1, True, 2) == (0, False)
    # Première absence : pas encore de sortie
    assert copy_engine.exit_confirmation_step(0, False, 2) == (1, False)
    # Deuxième absence consécutive : sortie
    assert copy_engine.exit_confirmation_step(1, False, 2) == (2, True)


def test_find_trader_position_for_coin():
    positions = [{"coin": "XYZ:GOLD", "side": "long"}, {"coin": "PAXG", "side": "short"}]
    assert copy_engine.find_trader_position_for_coin(positions, "GOLD")["side"] == "long"
    assert copy_engine.find_trader_position_for_coin(positions, "PAXG")["side"] == "short"
    assert copy_engine.find_trader_position_for_coin(positions, "BTC") is None


def test_proportional_sizing(monkeypatch):
    monkeypatch.setattr(copy_engine, "is_weekend_utc", lambda now=None: False)
    monkeypatch.setattr(
        copy_engine,
        "load_target_trader_for_asset",
        lambda mode, now_utc=None: {"address": "0xabc", "specialty": "GOLD_ONLY"},
    )
    monkeypatch.setattr(
        copy_engine,
        "fetch_wallet_state",
        lambda addr: {
            "account_value": 10000.0,
            "positions": [
                {
                    "coin": "PAXG",
                    "side": "long",
                    "entry_price": 2600.0,
                    "reference_price": 2605.0,
                    "notional": 5000.0,
                    "leverage": 5.0,
                    "dex": "",
                }
            ],
        },
    )
    res = copy_engine.compute_copy_targets(my_equity_usdc=200.0, max_leverage_cap=10.0)
    assert res["ok"] is True
    target = res["targets"]["PAXG"]
    # Trader exposé à 50 % de son capital -> 100 USDC sur 200 USDC
    assert target["desired_notional"] == 100.0
    assert target["entry_price"] == 2600.0
    assert target["leverage"] == 5.0


def test_proportional_sizing_refuses_unknown_trader_equity(monkeypatch):
    monkeypatch.setattr(copy_engine, "is_weekend_utc", lambda now=None: False)
    monkeypatch.setattr(
        copy_engine,
        "load_target_trader_for_asset",
        lambda mode, now_utc=None: {"address": "0xabc"},
    )
    monkeypatch.setattr(
        copy_engine,
        "fetch_wallet_state",
        lambda addr: {
            "account_value": 0.0,
            "positions": [
                {"coin": "PAXG", "side": "long", "entry_price": 2600.0, "notional": 5000.0, "leverage": 5.0}
            ],
        },
    )
    res = copy_engine.compute_copy_targets(my_equity_usdc=200.0)
    assert res["ok"] is False


def test_bot_copy_guard_defaults():
    import bot

    assert bot.COPY_MAX_LEVERAGE == 10
    assert bot.COPY_RISK_PCT_PER_TRADE == 1.0
    assert bot.COPY_SL_PCT == 0.5
    assert bot.COPY_MAX_ENTRY_DEVIATION_PCT == 0.25
    assert bot.COPY_EXIT_CONFIRMATIONS == 2
