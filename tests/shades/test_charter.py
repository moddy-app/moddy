"""shades/charter.md + charter.py: ids, completeness, compact form, version."""

from __future__ import annotations

import re

import pytest

from shades import charter

PLAN_RL = [f"RL-{i:02d}" for i in range(1, 17)]
PLAN_CR = [f"CR-{i:02d}" for i in range(1, 13)]


def test_every_rule_of_the_plan_is_there_once():
    c = charter.load()
    assert list(c.rules) == PLAN_RL + PLAN_CR
    assert len(set(c.ids)) == len(c.ids)


def test_long_form_has_each_rule_with_its_enforcer():
    long = charter.load().long
    for rule_id in PLAN_RL + PLAN_CR:
        section = long.split(f"### {rule_id} — ", 1)[1].split("\n### ", 1)[0]
        assert "**Enforced by:**" in section, rule_id
        assert re.search(r"\*\*Enforced by:\*\* (code|prompt|both)", section), rule_id


def test_compact_form_is_extracted_and_short():
    compact = charter.compact()
    assert compact.startswith("COMMON CHARTER")
    assert "<!--" not in compact and "### " not in compact
    assert len(compact) < 6000  # injected in every turn


def test_version_is_a_stable_file_hash():
    text = charter.CHARTER_PATH.read_text(encoding="utf-8")
    assert charter.parse(text).version == charter.version()
    assert charter.parse(text + "\n").version != charter.version()
    assert re.fullmatch(r"[0-9a-f]{12}", charter.version())


def test_english_only():
    assert "Ne jamais" not in charter.load().compact
    assert all(ord(ch) < 0x2000 or ch in "—…→" for ch in charter.load().compact)


def test_malformed_charter_is_refused():
    with pytest.raises(charter.CharterError):
        charter.parse("no sections")
    text = charter.CHARTER_PATH.read_text(encoding="utf-8")
    dup = text.replace("RL-02 Never do", "RL-01 Never do", 1)
    with pytest.raises(charter.CharterError):
        charter.parse(dup)
