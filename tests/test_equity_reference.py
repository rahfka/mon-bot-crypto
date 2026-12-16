"""Le capital de référence doit être l'équité perp, pas le total spot+perp."""

import bot


class _FakeExchange:
    def __init__(self, balance):
        self._balance = balance

    def fetch_balance(self):
        return self._balance


def test_total_ignore_le_spot_agrege(monkeypatch):
    # Compte unifié : ccxt rapporte un total USDC spot+perp (181) alors
    # que l'équité perp n'est que de 34,68. Le total retenu doit être
    # libre + marge utilisée.
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "HL_PRIVATE_KEY", "x")
    monkeypatch.setattr(bot, "HL_WALLET_ADDRESS", "0xabc")
    monkeypatch.setattr(bot, "ensure_markets_loaded", lambda: None)
    monkeypatch.setattr(
        bot, "exchange", _FakeExchange({"USDC": {"free": 34.68, "used": 0.0, "total": 181.0}})
    )
    free, total = bot.get_free_and_total_usdc()
    assert free == 34.68
    assert total == 34.68


def test_total_avec_marge_utilisee(monkeypatch):
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot, "HL_PRIVATE_KEY", "x")
    monkeypatch.setattr(bot, "HL_WALLET_ADDRESS", "0xabc")
    monkeypatch.setattr(bot, "ensure_markets_loaded", lambda: None)
    monkeypatch.setattr(
        bot, "exchange", _FakeExchange({"USDC": {"free": 27.4, "used": 7.28, "total": 181.0}})
    )
    free, total = bot.get_free_and_total_usdc()
    assert free == 27.4
    assert abs(total - 34.68) < 1e-9
