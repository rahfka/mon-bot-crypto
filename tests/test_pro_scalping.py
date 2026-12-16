"""Tests du scalping pro multi-timeframe (signaux purs, sans réseau)."""

import pro_scalping


def _h4_long():
    return {"close": 47000.0, "ema50": 46000.0, "ema200": 44000.0}


def _h1_long():
    return {"ema21": 46500.0, "ema50": 45500.0, "adx": 28.0}


def _m15_long_trigger():
    return {
        "open": 46800.0,
        "high": 47100.0,
        "low": 46650.0,
        "close": 47050.0,
        "ema21": 46850.0,
        "atr": 120.0,
        "atr_pct": 0.26,
        "rsi7": 58.0,
        "rsi7_prev": 52.0,
        "vol_ratio": 1.3,
    }


def test_signal_long_complet():
    sig = pro_scalping.evaluate_pro_signal(_h4_long(), _h1_long(), _m15_long_trigger())
    assert sig["side"] == "long"
    # SL = 1.2 x ATR% = 0.312 %, TP = 2R
    assert sig["sl_pct"] == 0.312
    assert sig["tp_pct"] == 0.624
    assert sig["blocked_by"] == []


def test_signal_short_miroir():
    h4 = {"close": 43000.0, "ema50": 44000.0, "ema200": 46000.0}
    h1 = {"ema21": 43500.0, "ema50": 44500.0, "adx": 30.0}
    m15 = {
        "open": 43200.0, "high": 43350.0, "low": 42900.0, "close": 42950.0,
        "ema21": 43150.0, "atr": 110.0, "atr_pct": 0.26,
        "rsi7": 42.0, "rsi7_prev": 48.0, "vol_ratio": 1.2,
    }
    sig = pro_scalping.evaluate_pro_signal(h4, h1, m15)
    assert sig["side"] == "short"


def test_biais_4h_neutre_bloque():
    h4 = {"close": 44500.0, "ema50": 43800.0, "ema200": 44000.0}
    sig = pro_scalping.evaluate_pro_signal(h4, _h1_long(), _m15_long_trigger())
    assert sig["side"] is None
    assert any("biais 4h" in r for r in sig["blocked_by"])


def test_adx_faible_bloque():
    h1 = {"ema21": 46500.0, "ema50": 45500.0, "adx": 12.0}
    sig = pro_scalping.evaluate_pro_signal(_h4_long(), h1, _m15_long_trigger())
    assert sig["side"] is None
    assert any("ADX" in r for r in sig["blocked_by"])


def test_sans_repli_bloque():
    m15 = _m15_long_trigger()
    m15["low"] = 47000.0  # jamais revenu vers l'EMA21 (46850 + 0.5*120 = 46910)
    sig = pro_scalping.evaluate_pro_signal(_h4_long(), _h1_long(), m15)
    assert sig["side"] is None
    assert any("repli" in r for r in sig["blocked_by"])


def test_sl_borne():
    m15 = _m15_long_trigger()
    m15["atr_pct"] = 0.79  # 1.2 x 0.79 = 0.948 -> borné à 0.80
    sig = pro_scalping.evaluate_pro_signal(_h4_long(), _h1_long(), m15)
    assert sig["side"] == "long"
    assert sig["sl_pct"] == 0.80
    assert sig["tp_pct"] == 1.60


def test_bot_pro_defaults():
    import bot

    assert bot.PRO_SCALPING_ENABLED is True
    assert bot.PRO_RISK_PCT_PER_TRADE == 1.0
    assert bot.PRO_MAX_LEVERAGE == 10
