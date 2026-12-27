"""Tests stratégie v2 : biais 1D, confirmation 4H, trailing R, garde rearm."""

import pro_scalping


def _d1_long():
    return {"close": 110.0, "ema50": 105.0, "ema200": 100.0}


def _d1_short():
    return {"close": 90.0, "ema50": 95.0, "ema200": 100.0}


def _h4_long():
    return {"ema21": 106.0, "ema50": 104.0, "adx": 28.0}


def _h4_short():
    return {"ema21": 94.0, "ema50": 96.0, "adx": 28.0}


def _m15_long_trigger():
    return {
        "open": 104.0, "high": 106.0, "low": 103.8, "close": 105.5,
        "ema21": 104.2, "atr": 1.0, "atr_pct": 0.30,
        "rsi7": 58.0, "rsi7_prev": 52.0, "vol_ratio": 1.3,
    }


def _m15_short_trigger():
    return {
        "open": 96.0, "high": 96.2, "low": 94.0, "close": 94.5,
        "ema21": 95.8, "atr": 1.0, "atr_pct": 0.30,
        "rsi7": 42.0, "rsi7_prev": 48.0, "vol_ratio": 1.3,
    }


def test_signal_long_complet():
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), _h4_long(), _m15_long_trigger())
    assert sig["side"] == "long"
    assert sig["bias"] == "long"
    assert sig["sl_pct"] == 0.36
    assert sig["tp_pct"] == 1.44  # plafond 4R


def test_signal_short_complet():
    sig = pro_scalping.evaluate_pro_signal(_d1_short(), _h4_short(), _m15_short_trigger())
    assert sig["side"] == "short"
    assert sig["bias"] == "short"


def test_biais_1d_neutre_ne_bloque_plus():
    # v2.2 : direction = structure 4H, biais 1D informatif seulement.
    d1 = {"close": 101.0, "ema50": 99.0, "ema200": 100.0}
    sig = pro_scalping.evaluate_pro_signal(d1, _h4_long(), _m15_long_trigger())
    assert sig["side"] == "long"
    assert sig["bias_1d"] is None


def test_direction_4h_symetrique_contre_1d():
    # Cas 26/12 inversé : 1D haussier, 4H baissière -> short évalué.
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), _h4_short(), _m15_short_trigger())
    assert sig["side"] == "short"
    assert sig["bias"] == "short"
    assert sig["bias_1d"] == "long"


def test_cas_26_dec_1d_baissier_4h_haussiere_long():
    # Cas réel 26/12 : biais 1D short, structure 4H haussière, déclencheur
    # long complet -> long (avant v2.2 : refus permanent, aucun long évalué).
    sig = pro_scalping.evaluate_pro_signal(_d1_short(), _h4_long(), _m15_long_trigger())
    assert sig["side"] == "long"
    assert sig["bias_1d"] == "short"
    assert sig["sl_pct"] == 0.36 and sig["tp_pct"] == 1.44


def test_structure_4h_neutre_bloque():
    h4 = {"ema21": 100.0, "ema50": 100.0, "adx": 28.0}
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), h4, _m15_long_trigger())
    assert sig["side"] is None
    assert any("4H" in r for r in sig["blocked_by"])


def test_adx_4h_faible_bloque():
    h4 = _h4_long()
    h4["adx"] = 12.0
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), h4, _m15_long_trigger())
    assert sig["side"] is None
    assert any("ADX 4H" in r for r in sig["blocked_by"])


def test_adx_15_passe_en_v2_1():
    # v2.1 (21/12/2026) : ADX 15 suffit, l'ancien seuil était 20.
    h4 = _h4_long()
    h4["adx"] = 15.0
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), h4, _m15_long_trigger())
    assert sig["side"] == "long"


def test_pas_de_repli_bloque():
    m15 = _m15_long_trigger()
    m15["low"] = 106.0
    m15["close"] = 107.0
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), _h4_long(), m15)
    assert sig["side"] is None
    assert any("repli" in r for r in sig["blocked_by"])


def test_volume_faible_bloque():
    m15 = _m15_long_trigger()
    m15["vol_ratio"] = 0.5
    sig = pro_scalping.evaluate_pro_signal(_d1_long(), _h4_long(), m15)
    assert sig["side"] is None
    assert any("volume" in r for r in sig["blocked_by"])


# --- Trailing « laisser courir » ---

def test_trailing_long_phases():
    entry, sl_pct = 100.0, 0.5
    # Avant +0,5R : stop initial (seuils PR #32 du 26/12).
    assert pro_scalping.trailing_sl_price("long", entry, 100.2, sl_pct, 0.4) == 99.5
    # Entre +0,5R et +0,75R : breakeven frais couverts (+0,10 %).
    assert pro_scalping.trailing_sl_price("long", entry, 100.3, sl_pct, 0.6) == 100.1
    # À partir de +0,75R : trailing 0,35R (0,175) derrière le pic.
    assert abs(pro_scalping.trailing_sl_price("long", entry, 102.0, sl_pct, 4.0) - 101.825) < 1e-9
    # Le trailing ne repasse jamais sous le breakeven.
    assert abs(pro_scalping.trailing_sl_price("long", entry, 100.4, sl_pct, 0.8) - 100.225) < 1e-9


def test_trailing_short_phases():
    entry, sl_pct = 100.0, 0.5
    assert pro_scalping.trailing_sl_price("short", entry, 99.8, sl_pct, 0.4) == 100.5
    assert pro_scalping.trailing_sl_price("short", entry, 99.7, sl_pct, 0.6) == 99.9
    assert abs(pro_scalping.trailing_sl_price("short", entry, 98.0, sl_pct, 4.0) - 98.175) < 1e-9


def test_pro_tp_price_plafond_4r():
    # Cas réel du 2026-12-17 : short BTC @ 45386, SL 45608 (0,4891 %),
    # objectif exchange affiché 44500 (plafond 4R).
    tp = pro_scalping.pro_tp_price("short", 45386.0, 0.4891)
    assert abs(tp - 44498.5) < 1.0
    # Le prix de sortie du bug legacy (45194,50) ne doit pas être un TP pro.
    assert tp < 45194.50
    # tp_pct du signal prioritaire quand il est fourni.
    assert pro_scalping.pro_tp_price("long", 100.0, 0.5, 1.44) == 101.44
    assert pro_scalping.pro_tp_price("short", 100.0, 0.5, 1.44) == 98.56


def test_gestion_pro_sans_tp_legacy():
    """Régression 2026-12-17 : la gestion pro recalculait son objectif avec
    tp_dist_ratio (legacy 1,85 * ATR 5m) et a fermé le premier trade pro
    à ~0,42 % (pic 0,58R) au lieu de laisser courir vers le trailing.
    Le bloc pro de check_signal ne doit plus référencer tp_dist_ratio."""
    import ast
    import pathlib

    src = pathlib.Path(__file__).resolve().parent.parent / "bot.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "check_signal"
    )
    # Localiser le bloc « if is_pro_pos and pro_risk_usdc > 0 ... ».
    pro_block = None
    for node in ast.walk(fn):
        if isinstance(node, ast.If) and "is_pro_pos" in ast.unparse(node.test):
            pro_block = node
            break
    assert pro_block is not None
    names = {n.id for n in ast.walk(pro_block) if isinstance(n, ast.Name)}
    assert "tp_dist_ratio" not in names
    assert "tp_price_pro" in names


def test_exit_reason():
    assert pro_scalping.exit_reason_for(0.4, -1.0) == "SL"
    assert pro_scalping.exit_reason_for(0.6, 0.1) == "BE"
    assert pro_scalping.exit_reason_for(1.2, 0.1) == "TRAIL"
    assert pro_scalping.exit_reason_for(2.0, 1.4) == "TRAIL"
    assert pro_scalping.exit_reason_for(4.0, 3.9) == "TP"


def test_r_multiple():
    assert pro_scalping.compute_r_multiple(0.35, 0.175) == 2.0
    assert pro_scalping.compute_r_multiple(-0.175, 0.175) == -1.0
    assert pro_scalping.compute_r_multiple(1.0, 0.0) == 0.0


# --- Garde « signal complet nouveau » ---

def test_rearm_bloque_reentree_immediate():
    state = pro_scalping.rearm_on_stop(None, "short", 1000)
    allowed, state = pro_scalping.rearm_update(state, "short", 1000)
    assert allowed is False
    # Même bougie, signal toujours présent : toujours bloqué.
    allowed, state = pro_scalping.rearm_update(state, "short", 1000)
    assert allowed is False


def test_rearm_reset_puis_nouveau_signal():
    # Adapté le 23/12/2026 (rearm renforcé) : avant, 1 bougie sans signal
    # suffisait à réarmer ; il en faut désormais REARM_RESET_BARS (4)
    # consécutives. Le reste du scénario est inchangé.
    assert pro_scalping.REARM_RESET_BARS == 4
    state = pro_scalping.rearm_on_stop(None, "short", 1000)
    # Bougies 1 à 3 sans signal : toujours bloqué, compteur incrémenté.
    for i, bar_ts in enumerate((2000, 3000, 4000), start=1):
        allowed, state = pro_scalping.rearm_update(state, None, bar_ts)
        assert allowed is False
        assert state["need_reset"] is True
        assert state["reset_bars"] == i
    # 4e bougie sans signal : réinitialisation observée.
    allowed, state = pro_scalping.rearm_update(state, None, 5000)
    assert allowed is True
    assert state["need_reset"] is False
    assert state["reset_bars"] == 0
    # Nouveau signal complet ensuite : autorisé.
    allowed, state = pro_scalping.rearm_update(state, "short", 6000)
    assert allowed is True


def test_rearm_signal_reapparu_remet_compteur_a_zero():
    state = pro_scalping.rearm_on_stop(None, "short", 1000)
    for bar_ts in (2000, 3000, 4000):
        allowed, state = pro_scalping.rearm_update(state, None, bar_ts)
        assert allowed is False
    assert state["reset_bars"] == 3
    # Signal complet même sens avant la 4e bougie : bloqué, compte à zéro.
    allowed, state = pro_scalping.rearm_update(state, "short", 5000)
    assert allowed is False
    assert state["need_reset"] is True
    assert state["reset_bars"] == 0
    # Il faut de nouveau 4 bougies sans signal pour débloquer.
    for bar_ts in (6000, 7000, 8000):
        allowed, state = pro_scalping.rearm_update(state, None, bar_ts)
        assert allowed is False
    allowed, state = pro_scalping.rearm_update(state, None, 9000)
    assert allowed is True
    assert state["need_reset"] is False


def test_rearm_meme_bougie_ne_compte_quune_fois():
    state = pro_scalping.rearm_on_stop(None, "short", 1000)
    # Plusieurs scans sur la même bougie clôturée sans signal : 1 compte.
    for _ in range(5):
        allowed, state = pro_scalping.rearm_update(state, None, 2000)
        assert allowed is False
    assert state["reset_bars"] == 1
    assert state["need_reset"] is True


def test_rearm_etat_ancien_sans_compteur():
    # État persisté d'avant le correctif (pas de reset_bars) : le compte
    # repart de 0, pas de déblocage immédiat au redéploiement.
    state = {"need_reset": True, "stopped_side": "short", "last_bar_ts": 1000}
    allowed, state = pro_scalping.rearm_update(state, None, 2000)
    assert allowed is False
    assert state["reset_bars"] == 1
    assert state["need_reset"] is True


def test_rearm_sens_oppose_autorise():
    # Règle inchangée par le rearm renforcé : le sens opposé réarme
    # immédiatement, même en plein compte de bougies sans signal.
    state = pro_scalping.rearm_on_stop(None, "short", 1000)
    allowed, state = pro_scalping.rearm_update(state, None, 2000)
    assert allowed is False
    assert state["reset_bars"] == 1
    allowed, state = pro_scalping.rearm_update(state, "long", 3000)
    assert allowed is True
    assert state["need_reset"] is False
    assert state["reset_bars"] == 0


def test_rearm_sans_stop_toujours_autorise():
    allowed, _ = pro_scalping.rearm_update(None, "long", 5000)
    assert allowed is True


def test_pro_schedule_btc_semaine_autorise():
    # Régression 2026-12-17 : le planning copy bloquait le BTC pro en semaine.
    assert pro_scalping.pro_schedule_block("major", is_weekend=False) is None
    assert pro_scalping.pro_schedule_block("major", is_weekend=True) is None


def test_pro_schedule_or_weekend_bloque_sauf_autorisation():
    assert pro_scalping.pro_schedule_block("gold", is_weekend=True) is not None
    assert pro_scalping.pro_schedule_block("gold", is_weekend=True, weekend_gold_allowed=True) is None
    assert pro_scalping.pro_schedule_block("gold", is_weekend=False) is None


def test_keepalive_thread_start_sans_suffixe():
    """Régression 2026-12-17 : un suffixe .lower() == "true" orphelin
    s'était collé à Thread(...).start() et crashait bot_loop au démarrage.
    La syntaxe restait valide, d'où ce test structurel."""
    import ast
    import pathlib

    src = pathlib.Path(__file__).resolve().parent.parent / "bot.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "maybe_keepalive_ping"
    )
    last = fn.body[-1]
    assert isinstance(last, ast.Expr)
    assert isinstance(last.value, ast.Call)
    assert isinstance(last.value.func, ast.Attribute) and last.value.func.attr == "start"


def test_exit_reason_from_fill_t7_trailing_pas_tp():
    """T7 du 19/12/2026 : sortie à 46 797, objectif 46 513, stop trailing
    à 46 636 (profit verrouillé) -> TRAIL, même si un R surestimé
    ferait dire « TP » à l'ancienne déduction."""
    reason = pro_scalping.exit_reason_from_fill(
        "short", 47167.0, 46797.0,
        tp_price=46513.0, sl_price=46636.0, initial_sl_price=47331.0,
        peak_r=3.74, net_r=9.42,
    )
    assert reason == "TRAIL"


def test_exit_reason_from_fill_tp_sl_be():
    assert pro_scalping.exit_reason_from_fill(
        "short", 47167.0, 46520.0, tp_price=46513.0,
        sl_price=46636.0, initial_sl_price=47331.0,
    ) == "TP"
    assert pro_scalping.exit_reason_from_fill(
        "short", 47167.0, 47328.0, tp_price=46513.0,
        sl_price=47331.0, initial_sl_price=47331.0,
    ) == "SL"
    assert pro_scalping.exit_reason_from_fill(
        "long", 100.0, 100.05, tp_price=104.0,
        sl_price=100.0, initial_sl_price=99.0,
    ) == "BE"
    # Sans prix de sortie : repli sur la déduction par le R.
    assert pro_scalping.exit_reason_from_fill(
        "short", 47167.0, 0.0, peak_r=0.2, net_r=-1.0,
    ) == "SL"


# --- Garde frais GOLD (23/12/2026) ---
# sl_pct = 1,2 * atr_pct : atr_pct 0,1667 -> stop 0,20 % ; 0,3333 -> 0,40 %.

def test_gold_stop_serre_refuse():
    m15 = _m15_long_trigger()
    m15["atr_pct"] = 0.1667
    sig = pro_scalping.evaluate_pro_signal(
        _d1_long(), _h4_long(), m15, asset_class="gold"
    )
    assert sig["side"] is None
    assert sig["sl_pct"] == 0.2
    assert any("stop GOLD trop serré" in r and "0.35" in r for r in sig["blocked_by"])


def test_gold_stop_large_accepte():
    m15 = _m15_long_trigger()
    m15["atr_pct"] = 0.3333
    sig = pro_scalping.evaluate_pro_signal(
        _d1_long(), _h4_long(), m15, asset_class="gold"
    )
    assert sig["side"] == "long"
    assert sig["sl_pct"] == 0.4


def test_btc_stop_serre_accepte():
    # BTC inchangé : frais aller-retour ~0,07 %, stop 0,20 % accepté.
    m15 = _m15_long_trigger()
    m15["atr_pct"] = 0.1667
    sig = pro_scalping.evaluate_pro_signal(
        _d1_long(), _h4_long(), m15, asset_class="major"
    )
    assert sig["side"] == "long"
    assert sig["sl_pct"] == 0.2
