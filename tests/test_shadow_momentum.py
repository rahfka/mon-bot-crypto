"""Tests de la variante momentum en ombre (logique pure)."""

import shadow_momentum as sm


def _d1(bias="short"):
    if bias == "short":
        return {"close": 45000.0, "ema50": 46000.0, "ema200": 48000.0}
    return {"close": 50000.0, "ema50": 49000.0, "ema200": 47000.0}


def _h4(adx=18.0):
    return {"adx": adx}


def _m15_short_breakout():
    return {
        "close": 44900.0,
        "ema21": 45400.0,
        "atr": 120.0,
        "donchian_high_20": 46000.0,
        "donchian_low_20": 45000.0,
        "vol_ratio": 1.8,
        "bar_ts": 1_700_000_000,
        "high": 45100.0,
        "low": 44850.0,
    }


def test_cassure_baissiere_valide():
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), _m15_short_breakout())
    assert sig["side"] == "short"
    # Stop borné à 3 ATR : 44900 + 360
    assert sig["sl"] == 44900.0 + 360.0
    assert sig["tp"] == 44900.0 - 4 * 360.0


def test_pas_de_cassure_pas_de_signal():
    m15 = _m15_short_breakout()
    m15["close"] = 45100.0  # dans le canal
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), m15)
    assert sig["side"] is None
    assert any("cassure" in b for b in sig["blocked_by"])


def test_adx_et_volume_bloquent():
    sig = sm.evaluate_shadow_signal(_d1(), _h4(adx=11.0), _m15_short_breakout())
    assert sig["side"] is None
    m15 = _m15_short_breakout()
    m15["vol_ratio"] = 0.6
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), m15)
    assert sig["side"] is None


def test_gestion_tp_et_stop_prudent():
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), _m15_short_breakout())
    pos = sm.open_shadow_position("BTC", sig, 1_700_000_000)
    # Bougie touchant stop ET TP : le stop gagne (hypothèse prudente).
    bar = {"bar_ts": 1_700_000_900, "high": 45500.0, "low": 43000.0, "close": 44000.0}
    closed = sm.update_shadow_position(pos, bar)
    assert closed is not None
    assert closed["reason"] in ("SL", "BE", "TRAIL")
    assert closed["r"] <= 0


def test_breakeven_puis_trailing():
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), _m15_short_breakout())
    pos = sm.open_shadow_position("BTC", sig, 1_700_000_000)
    # Descente à +2R : BE + trailing actifs, stop remonté à +1,5R.
    bar = {"bar_ts": 1_700_000_900, "high": 44950.0, "low": 44900.0 - 720.0, "close": 44300.0}
    assert sm.update_shadow_position(pos, bar) is None
    assert pos["be_active"] is True
    assert pos["trailing_active"] is True
    assert pos["sl"] == 44900.0 - 1.5 * 360.0
    # Retour au stop trailing : clôture TRAIL à +1,5R.
    bar2 = {"bar_ts": 1_700_001_800, "high": 44400.0, "low": 44200.0, "close": 44350.0}
    closed = sm.update_shadow_position(pos, bar2)
    assert closed["reason"] == "TRAIL"
    assert closed["r"] == 1.5


def test_sortie_temps_48h():
    sig = sm.evaluate_shadow_signal(_d1(), _h4(), _m15_short_breakout())
    pos = sm.open_shadow_position("BTC", sig, 1_700_000_000)
    bar = {"bar_ts": 1_700_000_000 + 49 * 3600, "high": 45000.0, "low": 44800.0, "close": 44950.0}
    closed = sm.update_shadow_position(pos, bar)
    assert closed["reason"] == "TIME"


def test_stats_activation():
    journal = [{"r": 1.0} for _ in range(29)]
    assert sm.shadow_stats(journal)["activation_ready"] is False
    journal.append({"r": 1.0})
    stats = sm.shadow_stats(journal)
    assert stats["closed"] == 30
    assert stats["expectancy_r"] == 1.0
    assert stats["activation_ready"] is True
