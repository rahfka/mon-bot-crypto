# Paper forward levier 10 BTC — critères pré-enregistrés 29/12/2026

Combinaison moins mauvaise grille SL/TP 29/12 (aucun edge validé, 0 combo positive NOV+DEC) :
15m cassure 20 bougies, tendance 1h, long/short, marge 8,50 ×4 max, levier 10,
stop net −0,45 frais inclus, lock +0,35, trailing repli 0,05, frais 0,045 %/côté, capital paper 34.
Backtest : NOV −1,26, DEC −3,48 (88 trades, 3,1/jour, win 45 %).

## Critères d'arrêt / verdict (figés avant mesure, aucun ajustement en cours)
- Durée : 100 trades fermés OU 30 jours, premier atteint.
- Échec confirmé si net ≤ 0 à l'échéance, OU drawdown paper ≥ 6,80 (20 % capital) à tout moment, OU 10 pertes consécutives.
- Succès (à re-vérifier, pas d'activation auto) seulement si net > 0 ET winrate ≥ 50 % ET drawdown < 3,40 (10 %).
- Aucun passage réel sans décision explicite utilisateur après rapport complet.
- Rapport quotidien : trades fermés/ouverts, winrate, net, drawdown, pire séquence.
Journal séparé : state/forward-levier10.json. Aucun ordre réel, aucune clé Hyperliquid.
