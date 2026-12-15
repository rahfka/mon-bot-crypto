"""Tests du scanner : trades complets, métriques honnêtes, filtre scalper."""

import time

import hyper_scanner as hs

NOW_MS = int(time.time() * 1000)
HOUR = 3600 * 1000
DAY = 24 * HOUR


def _fill(ts, side, sz, px, closed_pnl=0.0, fee=0.05, coin="PAXG"):
    return {"time": ts, "side": side, "sz": sz, "px": px,
            "closedPnl": closed_pnl, "fee": fee, "coin": coin}


def _scalper_fills(n_trades=30, hold_hours=0.5):
    fills = []
    for i in range(n_trades):
        open_ts = NOW_MS - (n_trades - i) * 8 * HOUR
        close_ts = open_ts + int(hold_hours * HOUR)
        win = i % 3 != 2  # 2 gagnants sur 3
        pnl = 30.0 if win else -18.0
        fills.append(_fill(open_ts, "B", 1.0, 3700.0))
        fills.append(_fill(close_ts, "A", 1.0, 3705.0, closed_pnl=pnl))
    return fills


def _swing_fills():
    fills = []
    # 2 trades de 18 jours, comme le trader suivi actuel.
    fills.append(_fill(NOW_MS - 40 * DAY, "A", 1.0, 3617.0))
    fills.append(_fill(NOW_MS - 22 * DAY, "B", 1.0, 3690.0, closed_pnl=-500.0))
    fills.append(_fill(NOW_MS - 20 * DAY, "A", 1.0, 3600.0))
    fills.append(_fill(NOW_MS - 2 * DAY, "B", 1.0, 3550.0, closed_pnl=900.0))
    return fills


def test_reconstruction_trades_complets():
    trades = hs.reconstruct_trades(_scalper_fills(10))
    assert len(trades) == 10
    assert all(t["duration_hours"] == 0.5 for t in trades)
    # PnL net = closedPnl - frais (2 fills * 0.05)
    assert trades[0]["net_pnl"] == 30.0 - 0.10


def test_retournement_ferme_et_ouvre():
    fills = [
        _fill(NOW_MS - 3 * HOUR, "B", 1.0, 100.0),
        _fill(NOW_MS - 2 * HOUR, "A", 2.0, 110.0, closed_pnl=10.0),  # flip
        _fill(NOW_MS - 1 * HOUR, "B", 1.0, 105.0, closed_pnl=5.0),
    ]
    trades = hs.reconstruct_trades(fills)
    assert len(trades) == 2
    assert trades[0]["net_pnl"] == 10.0 - 0.10
    assert trades[1]["net_pnl"] == 5.0 - 0.05


def test_scalper_qualifie():
    fills = _scalper_fills(30)
    profile = hs._score_fills_subset(
        fills, 50000.0, 3.0, {"week_pnl": 500, "month_pnl": 2000, "month_roi": 0.1},
        "0xabc", "GOLD", [], total_net_pnl_all=400.0,
    )
    assert profile is not None
    assert profile["completed_trades"] == 30
    assert profile["median_hold_hours"] == 0.5
    assert 60 < profile["win_rate_pct"] < 70
    # Profit factor réel : (20*29.9) / (10*18.1) ≈ 3.3, pas un nombre délirant.
    assert 2.5 < profile["profit_factor"] < 4.0
    assert profile["qualified"] is True


def test_swing_rejete():
    profile = hs._score_fills_subset(
        _swing_fills(), 684000.0, 5.0, {"week_pnl": 5000, "month_pnl": 20000, "month_roi": 0.5},
        "0x8376", "GOLD", [], total_net_pnl_all=100000.0,
    )
    assert profile is None


def test_echantillon_trop_petit_rejete():
    profile = hs._score_fills_subset(
        _scalper_fills(8), 50000.0, 3.0, {}, "0xabc", "GOLD", [], total_net_pnl_all=100.0,
    )
    assert profile is None


def test_non_specialiste_rejete():
    # Scalper or rentable mais qui gagne 10x plus sur d'autres actifs.
    fills = _scalper_fills(30)
    profile = hs._score_fills_subset(
        fills, 50000.0, 3.0, {}, "0xabc", "GOLD", [], total_net_pnl_all=5000.0,
    )
    assert profile is None


def test_drawdown_calcule():
    trades = [
        {"open_ts": NOW_MS - 3 * DAY, "close_ts": NOW_MS - 2 * DAY, "net_pnl": 100.0, "duration_hours": 1.0},
        {"open_ts": NOW_MS - 2 * DAY, "close_ts": NOW_MS - 1 * DAY, "net_pnl": -60.0, "duration_hours": 1.0},
        {"open_ts": NOW_MS - 1 * DAY, "close_ts": NOW_MS, "net_pnl": 20.0, "duration_hours": 1.0},
    ]
    m = hs.compute_trade_metrics(trades, 1000.0, 3.0)
    assert m["max_drawdown_pct"] == 6.0
    assert m["completed_trades"] == 3


def test_diagnostic_raisons_echec():
    # Swing : rejeté pour échantillon insuffisant, raison explicite.
    ev = hs._evaluate_fills_subset(
        _swing_fills(), 684000.0, 5.0, {}, "0x8376", "GOLD", [], total_net_pnl_all=100000.0,
    )
    assert ev["profile"] is None
    assert "trades_insuffisants" in ev["failures"]

    # Non-spécialiste : la raison nomme le critère de spécialité.
    ev = hs._evaluate_fills_subset(
        _scalper_fills(30), 50000.0, 3.0, {}, "0xabc", "GOLD", [], total_net_pnl_all=5000.0,
    )
    assert ev["profile"] is None
    assert "specialite_faible" in ev["failures"]
    assert ev["metrics"]["completed_trades"] == 30


def test_near_miss_et_comptage():
    evals = [
        {"profile": None, "failures": ["specialite_faible"], "address": "0xnear", "asset": "GOLD",
         "metrics": {"completed_trades": 30, "expectancy_usd": 12.0}},
        {"profile": None, "failures": ["win_rate_bas", "drawdown_eleve", "pnl_net_negatif"], "address": "0xfar", "asset": "GOLD",
         "metrics": {"completed_trades": 40, "expectancy_usd": -3.0}},
        {"profile": {"address": "0xok"}, "failures": [], "address": "0xok", "asset": "GOLD",
         "metrics": {"completed_trades": 25, "expectancy_usd": 9.0}},
    ]
    near = hs._near_misses(evals)
    assert [n["address"] for n in near] == ["0xnear"]
    counts = hs._failure_counts(evals)
    assert counts["specialite_faible"] == 1
    assert counts["win_rate_bas"] == 1


def test_selection_union_pnl_et_roi():
    # Une baleine (gros PnL, petit ROI) et un petit scalper (petit PnL, gros ROI) :
    # l'union doit retenir les deux, là où le PnL seul écartait le scalper.
    cands = [
        {"address": "0xwhale", "month_pnl": 900000.0, "month_roi": 0.06},
        {"address": "0xscalper", "month_pnl": 800.0, "month_roi": 0.85},
        {"address": "0xmid", "month_pnl": 5000.0, "month_roi": 0.10},
    ]
    selected = hs._select_candidates(cands, 2)
    assert {c["address"] for c in selected} == {"0xwhale", "0xscalper"}


def test_plafond_compte_desactive_par_defaut():
    assert hs.MAX_ACCOUNT_VALUE == 0


def test_defauts_entonnoir_round2():
    assert hs.MIN_ACCOUNT_VALUE == 1000
    assert hs.MIN_WEEK_PNL == 25
    assert hs.MIN_MONTH_PNL == 100
    assert hs.TOP_CANDIDATES == 400
    assert hs.WINDOW_DAYS == 60
    # Les critères de qualification, eux, ne bougent pas.
    assert hs.MIN_COMPLETED_TRADES == 20
    assert hs.MAX_MEDIAN_HOLD_HOURS == 12


def test_near_miss_visible_des_10_trades():
    evals = [
        {"profile": None, "failures": ["trades_insuffisants"], "address": "0x12trades", "asset": "GOLD",
         "metrics": {"completed_trades": 12, "expectancy_usd": 40.0}},
        {"profile": None, "failures": ["trades_insuffisants"], "address": "0x5trades", "asset": "GOLD",
         "metrics": {"completed_trades": 5, "expectancy_usd": 90.0}},
    ]
    near = hs._near_misses(evals)
    assert [n["address"] for n in near] == ["0x12trades"]


def test_cibles_precedentes_conservees(tmp_path, monkeypatch):
    out = tmp_path / "best_trader.json"
    out.write_text('{"best_gold": {"address": "0xold"}, "best_btc": null}')
    monkeypatch.setattr(hs, "OUTPUT_FILE", str(out))
    result = {"best_gold": None, "best_btc": {"address": "0xnew"}}
    merged = hs._preserve_previous_targets(result)
    assert merged["best_gold"]["address"] == "0xold"
    assert merged["best_gold"]["stale"] is True
    assert merged["best_btc"]["address"] == "0xnew"
