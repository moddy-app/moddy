"""Importing Shades stays light (P1-09 §5.5, PLAN §15).

``shades``, ``actions`` and ``gateway.llm`` are imported by the main bot on
every start: none of them may pull a heavy library. Checked in a fresh
interpreter, like ``tests/test_minibots.py``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: Never pulled by these imports (numpy: only if nothing else loaded it).
HEAVY = ("torch", "numpy", "onnxruntime", "transformers", "sentence_transformers", "PIL",
         "c2pa", "openai", "anthropic", "google.generativeai", "mistralai", "groq", "ddtrace",
         "fastapi", "uvicorn", "cogs.automod")


def _run(code: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "DISCORD_TOKEN"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env=env, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize("modules", [
    "shades, shades.telemetry, shades.metrics, shades.errors",
    "actions, actions.registry, actions.runner, actions.adapters.ai_tools",
    "gateway.llm, gateway.llm.types, gateway.llm.catalog, gateway.llm.tiers",
    "shades.brain, shades.gate, shades.safety, shades.prompt, shades.context",
])
def test_imports_pull_nothing_heavy(modules):
    code = (f"import sys; import {modules};"
            f"heavy=[m for m in {HEAVY!r} if m in sys.modules];"
            "print('HEAVY=' + ','.join(heavy))")
    assert _run(code) == "HEAVY="


def test_telemetry_noop_never_imports_ddtrace():
    code = ("import sys; from shades import telemetry; t = telemetry.configure({});"
            "\nwith t.span('workflow', 'turn') as s: s.set(a=1)\n"
            "print('DD=' + str('ddtrace' in sys.modules or 'shades.telemetry_datadog' in sys.modules))")
    assert _run(code) == "DD=False"
