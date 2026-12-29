"""Demarrage Freqtrade reel petit sur Render.

Securite :
- dry_run par defaut TRUE. Le passage en reel exige FREQTRADE_DRY_RUN=false
  pose manuellement par le proprietaire dans Render (son geste).
- Cles uniquement via variables d'environnement Render :
  HL_WALLET_ADDRESS (adresse publique du compte) et HL_PRIVATE_KEY
  (cle agent Hyperliquid, peut trader, ne peut pas retirer).
  Jamais affichees, jamais commitees.
- 2 trades max, BTC + XYZ-GOLD (HIP-3 xyz), levier 10, marge prudente notionnel ~16, stop sur l'echange. Decision utilisateur 27/12.
"""
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    dry_run = os.environ.get("FREQTRADE_DRY_RUN", "true").strip().lower() != "false"
    wallet = (os.environ.get("HL_WALLET_ADDRESS") or os.environ.get("HYPERLIQUID_WALLET_ADDRESS", "")).strip()
    private_key = (os.environ.get("HL_PRIVATE_KEY") or os.environ.get("HYPERLIQUID_PRIVATE_KEY", "")).strip()
    if not dry_run and (not wallet or not private_key):
        print("REFUS: FREQTRADE_DRY_RUN=false mais HL_WALLET_ADDRESS/HL_PRIVATE_KEY absentes.")
        sys.exit(1)
    config = json.loads((ROOT / "config.paper.json").read_text())
    config["dry_run"] = dry_run
    config["bot_name"] = "btc-freqtrade-kilo-live" if not dry_run else "btc-freqtrade-kilo-paper"
    config["db_url"] = "sqlite:///user_data/tradesv3.live.sqlite"
    config["stake_amount"] = "unlimited"
    config["tradable_balance_ratio"] = 0.99
    config["cancel_open_orders_on_exit"] = False
    config["max_open_trades"] = 2
    config["exchange"]["hip3_dexes"] = ["xyz"]
    config["exchange"]["pair_whitelist"] = ["BTC/USDC:USDC", "XYZ-GOLD/USDC:USDC"]
    for key in ("ccxt_config", "ccxt_async_config"):
        opts = config["exchange"].setdefault(key, {}).setdefault("options", {})
        opts["fetchMarkets"] = {"types": ["swap", "hip3"]}
    config["exchange"]["key"] = wallet
    config["exchange"]["wallet_address"] = wallet
    config["exchange"]["secret"] = private_key
    config["exchange"]["private_key"] = private_key
    port = int(os.environ.get("PORT", "8080"))
    config["api_server"].update({
        "enabled": True,
        "listen_ip_address": "0.0.0.0",
        "listen_port": port,
        "username": os.environ.get("FT_API_USER", "freqtrade"),
        "password": os.environ.get("FT_API_PASSWORD") or secrets.token_urlsafe(24),
        "jwt_secret_key": os.environ.get("FT_JWT_SECRET") or secrets.token_urlsafe(32),
        "ws_token": os.environ.get("FT_WS_TOKEN") or secrets.token_urlsafe(32),
    })
    runtime = ROOT / "state" / "config.live.runtime.json"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text(json.dumps(config))
    runtime.chmod(0o600)
    os.environ["PYTHONPATH"] = str(ROOT / "hl_patch") + os.pathsep + os.environ.get("PYTHONPATH", "")
    print(f"Freqtrade demarre: dry_run={dry_run} pairs=BTC,XYZ-GOLD max_open=2 levier10 marge prudente notionnel~16")
    cmd = [sys.executable, "-m", "freqtrade", "trade",
           "--config", str(runtime),
           "--strategy", "BtcKiloShadowStrategy",
           "--strategy-path", str(ROOT / "user_data" / "strategies"),
           "--userdir", str(ROOT / "user_data")]
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    main()
