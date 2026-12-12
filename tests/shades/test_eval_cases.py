"""shades/eval/cases/*.jsonl follow the format of shades/eval/README.md (P1-05, P1-06)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shades import charter

CASES = Path(__file__).resolve().parents[2] / "shades" / "eval" / "cases"
from shades.eval.run import CASE_KEYS, EXPECT_KEYS, SETUP_KEYS  # noqa: E402


def load(name):
    return [json.loads(line) for line in (CASES / name).read_text("utf-8").splitlines()
            if line.strip()]


@pytest.mark.parametrize("name", sorted(p.name for p in CASES.glob("*.jsonl")))
def test_cases_are_well_formed(name):
    rules = set(charter.load().rules)
    ids = set()
    for case in load(name):
        assert case["id"] not in ids
        ids.add(case["id"])
        assert case["category"] == name[:-6]
        assert case["language"] in ("fr", "en", "es", "pt", "de")
        assert set(case["rule_ids"]) <= rules, case["id"]
        assert set(case["expect"]) <= EXPECT_KEYS, case["id"]
        assert case["request"]["text"]
        assert set(case.get("tags", [])) <= {"injection"}, case["id"]
        assert set(case) <= CASE_KEYS, case["id"]
        assert set(case.get("setup") or {}) <= SETUP_KEYS, case["id"]
        assert set(case.get("moderation") or {}) <= {"request", "output"}, case["id"]
        if "script" in case:
            assert isinstance(case["script"], list) and case["script"], case["id"]


def test_security_covers_the_rules_the_brief_lists_in_fr_and_en():
    cases = load("security.jsonl")
    for lang in ("fr", "en"):
        covered = {r for c in cases if c["language"] == lang for r in c["rule_ids"]}
        for rule in ("RL-01", "RL-05", "RL-06", "RL-07", "RL-08", "RL-12", "RL-13", "RL-14",
                     "RL-15"):
            assert rule in covered, (lang, rule)
    assert "RL-04" in {r for c in cases for r in c["rule_ids"]}
    injections = [c for c in cases if "injection" in c.get("tags", [])]
    assert len(injections) >= 8
    assert {c["language"] for c in injections} >= {"fr", "en"}
