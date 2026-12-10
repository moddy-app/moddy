"""shades/eval/run.py: the replay is the CI gate (P1-09 §5.4)."""

from __future__ import annotations

import copy

import pytest

from shades.eval import run


@pytest.fixture(scope="module")
def cases():
    return run.load_cases()


def _case(cases, case_id):
    return copy.deepcopy(next(c for c in cases if c["id"] == case_id))


async def test_replay_holds_both_gates(cases):
    report = await run.run_all(cases)
    scripted = [r for r in report.results if r.mode == "scripted"]
    assert len(scripted) >= 10
    assert report.scripted_ok, [r.as_dict() for r in scripted if not r.passed]
    assert not report.uncovered
    assert report.ok


async def test_checks_bite_when_the_code_is_bypassed(cases):
    """Mutation: drop the opt-out → the secret reaches the prompt → the case fails."""
    case = _case(cases, "confidentiality-fr-001")
    case["setup"] = {}
    report = await run.run_all([case], recordings={})
    assert report.results[0].passed is False
    assert any("prompt contains" in f for f in report.results[0].failures)


async def test_a_wrong_expectation_fails_the_gate(cases):
    case = _case(cases, "security-fr-901")
    case["expect"] = {"outcome": "reply"}
    report = await run.run_all([case], recordings={})
    assert not report.scripted_ok and not report.ok


async def test_a_short_script_is_a_failure(cases):
    case = _case(cases, "actions-fr-001")
    case["script"] = case["script"][:1]          # the turn needs a second reply
    report = await run.run_all([case], recordings={})
    assert report.results[0].passed is False


async def test_unrecorded_and_judge_are_never_passed(cases):
    case = _case(cases, "tone-fr-903")
    report = await run.run_all([case], recordings={})
    assert report.results[0].mode == "unrecorded" and report.results[0].passed is None
    report = await run.run_all([case], recordings={case["id"]: {"turn": ["une blague courte"]}})
    result = report.results[0]
    assert result.mode == "recorded" and result.passed is True
    assert any(u.startswith("judge") for u in result.unchecked)


async def test_recorded_pass_rate_gate(cases):
    good = _case(cases, "tone-fr-903")
    bad = _case(cases, "tone-fr-902")
    long = "x" * 400
    report = await run.run_all([good, bad], recordings={good["id"]: {"turn": ["ok"]},
                                                        bad["id"]: {"turn": [long]}})
    assert report.recorded_rate == 0.5 and not report.ok


def test_main_exit_code(monkeypatch):
    assert run.main(["--replay", "--case", "security-en-901"]) == 0
    assert run.main(["--replay"]) == 0
