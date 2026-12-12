"""P2-08: every sheet setting has its evaluation cases (PLAN §3.4, one setting = one effect)."""

from __future__ import annotations

from shades.eval import run
from shades.model import SETTINGS


def test_every_setting_has_a_scripted_and_a_live_case():
    cases = run.load_cases()
    missing = run.settings_coverage(cases)
    assert missing == {"scripted": [], "live": []}, missing


def test_case_settings_are_real_settings():
    for case in run.load_cases():
        assert set(case.get("settings") or []) <= set(SETTINGS), case["id"]


def test_coverage_detects_a_missing_setting():
    cases = [c for c in run.load_cases() if "character.warmth" not in (c.get("settings") or [])]
    missing = run.settings_coverage(cases)
    assert "character.warmth" in missing["scripted"] and "character.warmth" in missing["live"]
