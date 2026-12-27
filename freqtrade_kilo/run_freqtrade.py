#!/usr/bin/env python3
"""Run Freqtrade with the paper config, injecting only local proxy settings.

The committed config contains no proxy, key or secret. In Muse's sandbox,
Python HTTP clients need the egress proxy from the environment; on GitHub
Actions / Render this variable is normally absent and nothing is injected.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
base = json.loads((ROOT / "config.paper.json").read_text())
proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
if proxy:
    for key in ("ccxt_config", "ccxt_async_config"):
        base["exchange"].setdefault(key, {})["httpsProxy"] = proxy
runtime = ROOT / "state" / "config.runtime.json"
runtime.parent.mkdir(parents=True, exist_ok=True)
runtime.write_text(json.dumps(base, indent=2))
try:
    runtime.chmod(0o600)
except OSError:
    pass

args = sys.argv[1:] or ["trade"]
cmd = [
    str(ROOT / ".venv" / "bin" / "freqtrade"),
    *args,
    "--config", str(runtime),
    "--userdir", str(ROOT / "user_data"),
]
env = os.environ.copy()
env.setdefault("CRYPTO_FREQ_KILO_HOME", str(ROOT))
raise SystemExit(subprocess.call(cmd, cwd=ROOT, env=env))
