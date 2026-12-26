"""Stratégie autonome « tendance + trailing » (v2, décision utilisateur 2026-12-16).

Approche top-down inspirée des stratégies multi-timeframe :
- 4H : direction de structure (EMA21 vs EMA50) — long si haussière,
  short si baissière, symétrique (v2.2, 26/12/2026 : avant, le biais 1D
  baissier contredisant une structure 4H haussière bloquait tout trade,
  sans jamais évaluer le long). Le biais 1D reste calculé et journalisé
  (bias_1d) mais ne bloque plus ; ADX 4H >= seuil inchangé ;
- 15m : déclencheur — repli vers l'EMA21 (zone d'entrée mesurable, proche
  de l'« order block » des vidéos) puis bougie de reprise dans le sens du
  biais, RSI7 repassant du bon côté de 50, volatilité ni morte ni
  explosive, volume présent.

Sortie « laisser courir » : stop initial basé ATR 15m (borné), passage au
breakeven (frais couverts) à +1R, puis trailing à 0,5R derrière le meilleur
prix à partir de +1,5R. L'objectif exchange à 4R ne sert que de plafond de
sécurité ; c'est le trailing qui ferme le trade quand le repli commence à
manger les bénéfices.

Après un stop perdant, pas de délai fixe : la re-entrée dans le même sens
exige un signal complet nouveau, c'est-à-dire que les conditions du
déclencheur aient été observées non remplies sur REARM_RESET_BARS bougies
15m clôturées consécutives (réinitialisation), puis à nouveau remplies.
Voir rearm_update().

Fonctions pures : elles reçoivent des instantanés d'indicateurs (dicts) et
retournent un signal ou la liste des conditions bloquantes, pour que les
logs disent toujours pourquoi le bot n'a pas tradé.
"""

from __future__ import annotations

DEFAULTS = {
    # v2.1 (21/12/2026, décision utilisateur après 2 jours sans trade) :
    # seuils assouplis — ADX 20->15, volume 0,9->0,6, zone de repli
    # élargie (0,5->0,75 ATR), RSI 50->55/45. Le déclencheur (repli +
    # bougie de reprise), le risque 0,5 % et les sorties sont inchangés.
    # Les trades v2.1 sont jugés séparément de la v2 au bilan J+7.
    "adx_min": 15.0,
    "atr_min_pct": 0.05,
    "atr_max_pct": 0.80,
    "sl_atr_mult": 1.2,
    "sl_min_pct": 0.15,
    "sl_max_pct": 0.80,
    "tp_r": 4.0,
    "pullback_atr": 0.75,
    "vol_ratio_min": 0.6,
    "rsi_long_min": 45.0,
    "rsi_short_max": 55.0,
    "breakeven_r": 0.5,
    "trail_start_r": 0.75,
    "trail_distance_r": 0.35,
    "fees_buffer_pct": 0.10,
    # Garde frais GOLD (23/12/2026, fills réels du 22/12) : frais GOLD
    # mesurés 0,086 %/côté, aller-retour ~0,17 %, contre ~0,07 % sur BTC.
    # frais/R = 0,17 / stop % : à stop 0,15 % (plancher) les frais valent
    # ~1,15R, le breakeven en prix finit en perte nette. On refuse donc
    # les entrées GOLD dont le stop calculé est sous 0,35 % (frais
    # ≤ ~0,5R). BTC inchangé. Refus journalisé via blocked_by.
    "gold_min_sl_pct": 0.35,
}

STRATEGY_VERSION = "v2.2"

# Rearm renforcé (23/12/2026) : après une clôture pro perdante, la
# re-entrée même sens/symbole exige 4 bougies 15m clôturées consécutives
# sans signal complet (≈1 h), contre 1 seule auparavant — une seule
# bougie sans signal avait suffi à réarmer le BTC SHORT rouvert à 09:45
# après le stop-out de 08:22. Sens opposé inchangé (réarme
# immédiatement), aucun autre paramètre touché.
REARM_RESET_BARS = 4


def _f(d: dict, key: str, default: float = 0.0) -> float:
    try:
        return float((d or {}).get(key) or default)
    except Exception:
        return float(default)


def evaluate_pro_signal(
    d1: dict, h4: dict, m15: dict, cfg: dict | None = None, asset_class: str | None = None
) -> dict:
    """Évalue le signal v2. Retourne toujours un dict :

    {"side": "long"|"short"|None, "sl_pct": float, "tp_pct": float,
     "blocked_by": [raisons], "bias": "long"|"short"|None}
    """
    c = {**DEFAULTS, **(cfg or {})}
    blocked: list[str] = []

    # --- Biais 1D (informatif, journalisé, non bloquant depuis v2.2) ---
    d1_close, d1_ema50, d1_ema200 = _f(d1, "close"), _f(d1, "ema50"), _f(d1, "ema200")
    bias_1d = None
    if d1_close > 0 and d1_ema200 > 0:
        if d1_close > d1_ema200 and d1_ema50 > d1_ema200:
            bias_1d = "long"
        elif d1_close < d1_ema200 and d1_ema50 < d1_ema200:
            bias_1d = "short"

    # --- Direction 4H symétrique : long si EMA21 > EMA50, short si < ---
    h4_ema21, h4_ema50, h4_adx = _f(h4, "ema21"), _f(h4, "ema50"), _f(h4, "adx")
    if h4_ema21 <= 0 or h4_ema50 <= 0 or h4_ema21 == h4_ema50:
        blocked.append("structure 4H neutre ou données insuffisantes (EMA21 vs EMA50)")
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked,
                "bias": None, "bias_1d": bias_1d}
    bias = "long" if h4_ema21 > h4_ema50 else "short"
    if h4_adx < float(c["adx_min"]):
        blocked.append(f"ADX 4H faible ({h4_adx:.1f} < {float(c['adx_min']):.0f})")

    # --- Déclencheur 15m ---
    close, open_, high, low = _f(m15, "close"), _f(m15, "open"), _f(m15, "high"), _f(m15, "low")
    ema21, atr = _f(m15, "ema21"), _f(m15, "atr")
    atr_pct = _f(m15, "atr_pct")
    rsi, rsi_prev = _f(m15, "rsi7"), _f(m15, "rsi7_prev")
    vol_ratio = _f(m15, "vol_ratio", 1.0)

    if close <= 0 or ema21 <= 0 or atr <= 0:
        blocked.append("données 15m insuffisantes")
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked, "bias": bias, "bias_1d": bias_1d}

    if not (float(c["atr_min_pct"]) <= atr_pct <= float(c["atr_max_pct"])):
        blocked.append(f"volatilité 15m hors plage (ATR {atr_pct:.2f} %)")
    if vol_ratio < float(c["vol_ratio_min"]):
        blocked.append(f"volume 15m faible (ratio {vol_ratio:.2f})")

    pull_zone = float(c["pullback_atr"]) * atr
    if bias == "long":
        if low > ema21 + pull_zone:
            blocked.append("pas de repli vers l'EMA21 15m")
        if not (close > ema21 and close > open_):
            blocked.append("pas de bougie de reprise haussière 15m")
        if not (rsi > float(c["rsi_long_min"]) and rsi > rsi_prev):
            blocked.append(f"RSI7 15m non haussier ({rsi:.1f})")
    else:
        if high < ema21 - pull_zone:
            blocked.append("pas de repli vers l'EMA21 15m")
        if not (close < ema21 and close < open_):
            blocked.append("pas de bougie de reprise baissière 15m")
        if not (rsi < float(c["rsi_short_max"]) and rsi < rsi_prev):
            blocked.append(f"RSI7 15m non baissier ({rsi:.1f})")

    if blocked:
        return {"side": None, "sl_pct": 0.0, "tp_pct": 0.0, "blocked_by": blocked, "bias": bias, "bias_1d": bias_1d}

    sl_pct = min(
        max(float(c["sl_atr_mult"]) * atr_pct, float(c["sl_min_pct"])),
        float(c["sl_max_pct"]),
    )
    # Garde frais GOLD : stop trop serré = frais aller-retour (~0,17 %)
    # supérieurs à ~0,5R. Refus explicite, sl_pct conservé pour mesurer
    # la fréquence des signaux écartés dans les logs/journal.
    if asset_class == "gold" and sl_pct < float(c["gold_min_sl_pct"]):
        blocked.append(
            f"stop GOLD trop serré ({sl_pct:.2f} % < {float(c['gold_min_sl_pct']):.2f} %)"
            " — frais aller-retour ~0,17 % > 0,5R"
        )
        return {
            "side": None,
            "sl_pct": round(sl_pct, 4),
            "tp_pct": 0.0,
            "blocked_by": blocked,
            "bias": bias,
            "bias_1d": bias_1d,
        }
    tp_pct = float(c["tp_r"]) * sl_pct
    return {
        "side": bias,
        "sl_pct": round(sl_pct, 4),
        "tp_pct": round(tp_pct, 4),
        "blocked_by": [],
        "bias": bias,
        "bias_1d": bias_1d,
    }


def compute_r_multiple(net_usdc: float, risk_usdc: float) -> float:
    """Résultat d'un trade en multiples du risque initial (R)."""
    if risk_usdc <= 0:
        return 0.0
    return net_usdc / risk_usdc


def trailing_sl_price(
    side: str,
    entry: float,
    peak_price: float,
    sl_pct: float,
    peak_r: float,
    cfg: dict | None = None,
) -> float:
    """Prix du stop « laisser courir » selon le meilleur R atteint.

    - peak_r < breakeven_r : stop initial (entry ∓ sl_pct).
    - breakeven_r <= peak_r < trail_start_r : breakeven frais couverts
      (entry ± fees_buffer_pct dans le sens du gain).
    - peak_r >= trail_start_r : trailing à trail_distance_r derrière le
      meilleur prix, jamais sous le breakeven.
    """
    c = {**DEFAULTS, **(cfg or {})}
    if entry <= 0 or sl_pct <= 0:
        return entry
    sl_dist = entry * sl_pct / 100.0
    fees_dist = entry * float(c["fees_buffer_pct"]) / 100.0
    trail_dist = float(c["trail_distance_r"]) * sl_dist

    if side == "long":
        initial_sl = entry - sl_dist
        breakeven_sl = entry + fees_dist
        if peak_r < float(c["breakeven_r"]):
            return initial_sl
        if peak_r < float(c["trail_start_r"]):
            return breakeven_sl
        return max(breakeven_sl, peak_price - trail_dist)

    initial_sl = entry + sl_dist
    breakeven_sl = entry - fees_dist
    if peak_r < float(c["breakeven_r"]):
        return initial_sl
    if peak_r < float(c["trail_start_r"]):
        return breakeven_sl
    return min(breakeven_sl, peak_price + trail_dist)


def pro_tp_price(
    side: str,
    entry: float,
    sl_pct: float,
    tp_pct: float | None = None,
    cfg: dict | None = None,
) -> float:
    """Prix de l'objectif pro (plafond 4R), jamais l'objectif legacy ATR.

    tp_pct est celui du signal d'entrée (tp_r * sl_pct). À défaut (position
    restaurée d'avant ce correctif), on le reconstruit depuis sl_pct.
    Régression 2026-12-17 : la gestion recalculait l'objectif avec le
    réglage legacy (1,85 * ATR 5m) et a fermé le premier trade pro à
    ~0,42 % au lieu de laisser courir vers le trailing / plafond 4R.
    """
    c = {**DEFAULTS, **(cfg or {})}
    if entry <= 0:
        return entry
    dist_pct = float(tp_pct) if tp_pct else float(c["tp_r"]) * float(sl_pct or 0.0)
    if dist_pct <= 0:
        return entry
    if side == "long":
        return entry * (1.0 + dist_pct / 100.0)
    return entry * (1.0 - dist_pct / 100.0)


def exit_reason_for(peak_r: float, net_r: float, cfg: dict | None = None) -> str:
    """Raison de sortie déduite du parcours en R (pour le journal)."""
    c = {**DEFAULTS, **(cfg or {})}
    if net_r >= float(c["tp_r"]) - 0.5:
        return "TP"
    if peak_r >= float(c["trail_start_r"]):
        return "TRAIL"
    if peak_r >= float(c["breakeven_r"]):
        return "BE"
    return "SL"


def exit_reason_from_fill(
    side: str,
    entry_price: float,
    exit_price: float,
    tp_price: float = 0.0,
    sl_price: float = 0.0,
    initial_sl_price: float = 0.0,
    peak_r: float = 0.0,
    net_r: float = 0.0,
    cfg: dict | None = None,
) -> str:
    """Raison de sortie d'après le prix réel du fill de clôture.

    exit_reason_for déduit la raison du R net : si le R est faux
    (agrégation de fills, défaut du 19/12/2026 : +9,42R journalisé
    pour une sortie trailing à +2,26R), la raison est fausse aussi
    (« TP » alors que le prix de sortie 46 797 était loin de
    l'objectif 46 513). Ici on compare le prix de sortie réel aux
    niveaux de la position : objectif atteint -> TP ; stop encore
    au niveau initial -> SL ; stop ramené à l'entrée -> BE ; stop
    au-delà de l'entrée (profit verrouillé) -> TRAIL. Sans prix ou
    sans niveaux exploitables, repli sur exit_reason_for.
    """
    entry = float(entry_price or 0.0)
    exit_p = float(exit_price or 0.0)
    if entry <= 0 or exit_p <= 0 or side not in ("long", "short"):
        return exit_reason_for(peak_r, net_r, cfg)
    tol = entry * 0.002
    tp = float(tp_price or 0.0)
    sl = float(sl_price or 0.0)
    isl = float(initial_sl_price or 0.0)
    if tp > 0:
        if side == "short" and exit_p <= tp + tol:
            return "TP"
        if side == "long" and exit_p >= tp - tol:
            return "TP"
    if sl > 0:
        if isl > 0 and abs(sl - isl) <= tol:
            return "SL"
        if abs(sl - entry) <= tol:
            return "BE"
        if side == "short" and sl < entry - tol:
            return "TRAIL"
        if side == "long" and sl > entry + tol:
            return "TRAIL"
        return "SL"
    return exit_reason_for(peak_r, net_r, cfg)


def rearm_update(state: dict | None, sig_side: str | None, bar_ts: int) -> tuple[bool, dict]:
    """Garde anti-re-entrée immédiate après un stop perdant, sans délai fixe.

    state : {"need_reset": bool, "stopped_side": str|None,
             "last_bar_ts": int, "reset_bars": int}
    Retourne (entrée_autorisée, nouvel_état). L'état est persisté tel quel
    dans daily_state (pro_rearm_state), reset_bars compris ; un état
    d'avant ce correctif, sans reset_bars, repart de 0.

    - Sans need_reset : entrée autorisée.
    - Avec need_reset : chaque bougie 15m clôturée plus récente que la
      dernière vue et sans signal complet incrémente reset_bars ; à
      REARM_RESET_BARS bougies consécutives sans signal, la
      réinitialisation est observée et need_reset tombe. La même bougie
      relue à plusieurs scans ne compte qu'une fois.
    - Un signal complet dans le même sens avant la fin du compte remet
      reset_bars à zéro et reste bloqué.
    - Un signal dans le sens opposé au stop est une idée nouvelle :
      autorisé immédiatement, comme avant.
    """
    try:
        reset_bars = max(0, int((state or {}).get("reset_bars") or 0))
    except Exception:
        reset_bars = 0
    st = {
        "need_reset": bool((state or {}).get("need_reset")),
        "stopped_side": (state or {}).get("stopped_side"),
        "last_bar_ts": int((state or {}).get("last_bar_ts") or 0),
        "reset_bars": reset_bars,
    }
    if not st["need_reset"]:
        st["reset_bars"] = 0
        st["last_bar_ts"] = max(st["last_bar_ts"], int(bar_ts or 0))
        return True, st

    if sig_side and st["stopped_side"] and sig_side != st["stopped_side"]:
        st["need_reset"] = False
        st["stopped_side"] = None
        st["reset_bars"] = 0
        st["last_bar_ts"] = max(st["last_bar_ts"], int(bar_ts or 0))
        return True, st

    if sig_side is None:
        if int(bar_ts or 0) > st["last_bar_ts"]:
            st["reset_bars"] += 1
            st["last_bar_ts"] = int(bar_ts)
            if st["reset_bars"] >= REARM_RESET_BARS:
                st["need_reset"] = False
                st["stopped_side"] = None
                st["reset_bars"] = 0
                return True, st
        return False, st

    # Signal complet même sens (ou sens inconnu) : le compte repart de zéro.
    st["reset_bars"] = 0
    st["last_bar_ts"] = max(st["last_bar_ts"], int(bar_ts or 0))
    return False, st


def rearm_on_stop(state: dict | None, stopped_side: str, bar_ts: int) -> dict:
    """Arme la garde après une clôture perdante (stop)."""
    return {
        "need_reset": True,
        "stopped_side": stopped_side,
        "last_bar_ts": int(bar_ts or 0),
        "reset_bars": 0,
    }


def pro_schedule_block(asset_class: str, is_weekend: bool, weekend_gold_allowed: bool = False) -> str | None:
    """Garde de planning propre au scalping pro.

    Le planning historique (or en semaine, BTC le week-end) venait de la
    rotation copy-trading ; il ne s'applique pas à la stratégie pro, qui
    trade BTC et or tous les jours. Seule exception : l'or le week-end
    (liquidité réduite), sauf si weekend_gold_allowed.
    Retourne la raison du blocage, ou None si l'entrée est autorisée.
    """
    if asset_class == "gold" and is_weekend and not weekend_gold_allowed:
        return "OR désactivé le week-end (liquidité réduite)"
    return None
