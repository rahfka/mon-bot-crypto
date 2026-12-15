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
        "load_target_traders",
        lambda mode: [("GOLD", {"address": "0xabc", "specialty": "GOLD"})],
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
        "load_target_traders",
        lambda mode: [("GOLD", {"address": "0xabc"})],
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


def test_mode_all_deux_traders_choisit_le_plus_gros_notionnel(monkeypatch):
    # Mode ALL : le trader BTC (exposition 80 %) bat le trader or (20 %),
    # et chaque trader ne propose que sa spécialité.
    monkeypatch.setattr(
        copy_engine,
        "load_target_traders",
        lambda mode: [
            ("GOLD", {"address": "0xgold"}),
            ("BTC", {"address": "0xbtc"}),
        ],
    )

    def fake_state(addr):
        if addr == "0xgold":
            return {
                "account_value": 10000.0,
                "positions": [
                    {"coin": "PAXG", "side": "long", "entry_price": 2600.0,
                     "reference_price": 2600.0, "notional": 2000.0, "leverage": 5.0, "dex": ""},
                    {"coin": "BTC", "side": "long", "entry_price": 45000.0,
                     "reference_price": 45000.0, "notional": 9000.0, "leverage": 5.0, "dex": ""},
                ],
            }
        return {
            "account_value": 10000.0,
            "positions": [
                {"coin": "BTC", "side": "long", "entry_price": 45000.0,
                 "reference_price": 45000.0, "notional": 8000.0, "leverage": 5.0, "dex": ""},
            ],
        }

    monkeypatch.setattr(copy_engine, "fetch_wallet_state", fake_state)
    res = copy_engine.compute_copy_targets(
        my_equity_usdc=100.0, max_leverage_cap=10.0, allowed_asset="ALL"
    )
    assert res["ok"] is True
    target = res["targets"]["BTC"]
    assert target["trader_address"] == "0xbtc"
    assert target["desired_notional"] == 80.0
    assert len(res["candidates"]) == 2
    # Le BTC du trader or (9 000) n'est pas un candidat : hors spécialité.
    gold_cand = [c for c in res["candidates"] if c["trader_address"] == "0xgold"][0]
    assert gold_cand["coin"] == "PAXG"


def test_trader_holds_same_side_juge_le_bon_trader():
    book = {
        "0xgold": {"PAXG": "long"},
        "0xbtc": {"BTC": "short"},
    }
    # Le trader BTC tient BTC short : la copie BTC short reste synchronisée
    # même si le trader or n'a pas de BTC.
    assert copy_engine.trader_holds_same_side(book, "0xbtc", "BTC", "short") is True
    assert copy_engine.trader_holds_same_side(book, "0xbtc", "BTC", "long") is False
    assert copy_engine.trader_holds_same_side(book, "0xgold", "BTC", "short") is False
    # Sans adresse connue (ancienne position) : n'importe quel trader suivi.
    assert copy_engine.trader_holds_same_side(book, "", "PAXG", "long") is True


def test_bot_copy_guard_defaults():
    import bot

    assert bot.COPY_MAX_LEVERAGE == 10
    assert bot.COPY_RISK_PCT_PER_TRADE == 1.0
    assert bot.COPY_SL_PCT == 0.5
    assert bot.COPY_MAX_ENTRY_DEVIATION_PCT == 0.25
    assert bot.COPY_EXIT_CONFIRMATIONS == 2
    assert bot.COPY_BTC_EVERY_DAY is True
    assert bot.get_active_copy_asset_mode() == "ALL"
    assert bot.is_coin_allowed_for_copy("BTC") is True
    assert bot.is_coin_allowed_for_copy("PAXG") is True
    assert bot.is_coin_allowed_for_copy("ETH") is False
