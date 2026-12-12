"""RAM budget of Shades (P1-09 §5.5): the bench runs and stays in budget.

Budget (docs/infra/RAILWAY.md): import ≤ 16 MiB on top of the bot, process-side
memory kept per active server ≤ 32 KiB (state lives in Redis by design).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_bench_runs_and_stays_in_budget():
    env = {**os.environ, "DISCORD_TOKEN": "x"}
    out = subprocess.run([sys.executable, "-m", "shades.eval.bench_ram", "--guilds", "10",
                          "--channels", "2", "--turns", "2"], cwd=ROOT, capture_output=True,
                         text=True, env=env, timeout=180)
    assert out.returncode == 0, out.stderr[-2000:]
    start = out.stdout.index("{")
    result = json.loads(out.stdout[start:])
    assert result["import_kib"] <= 16 * 1024
    assert result["retained_per_guild_kib"] <= 32
