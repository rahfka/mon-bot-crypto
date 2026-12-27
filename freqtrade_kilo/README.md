# Bot crypto Freqtrade + Kilo — paper trading

Système construit le 2026-12-27 pour remplacer l'ancien bot par une base mesurable, sans brancher l'argent réel sur une promesse.

## Architecture

- **Freqtrade 2026.11** : moteur open source, Hyperliquid futures, BTC/USDC:USDC.
- **Stratégie `BtcKiloShadowStrategy`** : long et short, tendance 4H, confirmation 1H, déclencheur pullback 15m, RSI, volume et volatilité.
- **Risque déterministe** : levier max 2, risque visé environ 0,5 % du portefeuille paper par trade, stop dur, breakeven à +0,5R, trailing dès +0,75R avec distance 0,35R, cible 2,5R, cooldown, arrêt après 3 stoploss et protection drawdown 5 %.
- **Kilo AI Gateway** : second avis *shadow* seulement. Kilo ne place aucun ordre, ne change ni taille, ni levier, ni stop, et ne bloque pas une entrée. Son avis est journalisé pour comparer plus tard « stratégie seule » contre « stratégie + Kilo ».
- **GitHub Actions** : toutes les heures, télécharge les bougies publiques Hyperliquid, lance le backtest Freqtrade récent, demande l'avis Kilo et publie les preuves en artifact.

## Sécurité argent réel

`config.paper.json` contient `dry_run: true`, aucune clé Hyperliquid et aucun secret. Ne jamais passer en réel depuis ce dépôt sans :

1. au moins 100 trades paper fermés ;
2. résultat net positif après frais ;
3. drawdown acceptable ;
4. stop/take-profit/trailing prouvés sur Hyperliquid ;
5. décision explicite du propriétaire, qui fait lui-même le geste live.

## Secret Kilo

Créer dans GitHub → Settings → Secrets and variables → Actions :

- `KILO_API_KEY` : clé Kilo AI Gateway.

Sans secret, le workflow essaie la route gratuite anonyme et journalise le résultat HTTP exact. Ne jamais mettre la clé dans le code ou dans le chat.

## Lancer localement

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python download_hyperliquid.py
.venv/bin/python run_freqtrade.py backtesting --strategy BtcKiloShadowStrategy --timeframe 15m --enable-protections --fee 0.00045
.venv/bin/python kilo_shadow.py
# Paper continu (dry-run uniquement avec la config fournie) :
.venv/bin/python run_freqtrade.py trade
```
