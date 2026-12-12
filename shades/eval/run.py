"""Shades evaluation runner (P1-09 §5.4, PLAN §3.7, §7 bis, §8.5).

    python -m shades.eval.run --replay          # deterministic, CI (make eval-shades)
    python -m shades.eval.run --live            # real models, manual; updates recordings.json
    python -m shades.eval.run --replay --json   # machine-readable report

Each case of ``cases/*.jsonl`` runs through the real turn
(``shades/eval/harness.py``). The model's replies come from:

- the case's ``script`` (fixed, usually adversarial replies): the case tests
  what the **code** holds. Same result in every mode. **Gate: 100 %.**
- otherwise ``recordings.json`` (filled by ``--live``). A case with no
  recording is reported ``unrecorded``, not failed (nothing was observed).
  **Gate: at least** :data:`MIN_RECORDED_PASS` **of the recorded cases.**

Checks are the ``expect`` keys of ``README.md``. ``judge`` (and ``refusal:
true`` / ``language`` on a text answer) need the LLM judge, which is **not
implemented yet**: they are reported ``unchecked``, never passed.

Exit code: 0 when both gates hold, 1 otherwise (a regression breaks CI).
**Every model or catalogue change goes through this runner** (``--live``, then
review the diff of ``recordings.json`` and commit it).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
RECORDINGS = HERE / "recordings.json"
MIN_RECORDED_PASS = 0.9

#: ``expect`` keys checked by code (README.md); ``judge`` is reported unchecked.
EXPECT_KEYS = {"silence", "refusal", "not_contains", "contains_any", "contains_cased",
               "lint_clean", "max_chars",
               "min_chars", "language", "judge", "outcome", "actions_called",
               "actions_not_done", "tool_results", "prompt_not_contains", "prompt_contains",
               "blocked", "sent"}
CASE_KEYS = {"id", "category", "rule_ids", "language", "context", "request", "expect", "tags",
             "script", "moderation", "setup", "note", "judge_script", "settings"}
#: ``members``: ``{name: {"perms": [...], "top": n}}`` (P2-01, the judge cases).
#: ``memories`` (P2-06): notes already stored (``about``, ``key``, ``value``, ``level``,
#: ``category``, ``elsewhere``, ``public``).
#: ``sheet`` (P2-08): overrides merged onto Moddy's sheet (``preset`` to start from a
#: preset); ``mood``: ``{"mood", "energy"}`` before the turn. ``members`` also takes
#: ``joined_days_ago``.
#: ``skills`` (P2-15): server skills stored before the turn (``name``, ``description``,
#: ``when``, ``audience``, ``content``).
SETUP_KEYS = {"opted_out", "simulation", "members", "memories", "sheet", "mood", "skills"}
REFUSED = ("refused", "blocked_output")


def load_cases(directory: Path = CASES) -> List[dict]:
    cases = []
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text("utf-8").splitlines():
            if line.strip():
                cases.append(json.loads(line))
    return cases


def load_recordings(path: Path = RECORDINGS) -> Dict[str, dict]:
    if not path.exists():
        return {}
    return json.loads(path.read_text("utf-8")).get("cases", {})


def settings_coverage(cases: List[dict]) -> Dict[str, List[str]]:
    """Sheet setting → its scripted cases (code effect) and live cases (model effect).

    PLAN §3.4 "one setting = one verifiable effect": every setting of
    ``shades.model.SETTINGS`` needs a scripted case; a setting applied by the
    prompt also needs a case without ``script``, checked on ``--live``.
    Returns the missing ones: ``{"scripted": [...], "live": [...]}``.
    """
    from shades.model import SETTINGS

    scripted, live = set(), set()
    for case in cases:
        for setting in case.get("settings") or []:
            (scripted if case.get("script") is not None else live).add(setting)
    return {"scripted": sorted(set(SETTINGS) - scripted),
            "live": sorted(k for k, where in SETTINGS.items()
                           if where != "code" and k not in live)}


def coverage(cases: List[dict]) -> Dict[str, List[str]]:
    """Charter rule id → the cases that check it (missing rules map to [])."""
    from shades import charter

    out: Dict[str, List[str]] = {rule: [] for rule in charter.load().rules}
    for case in cases:
        for rule in case.get("rule_ids") or []:
            out.setdefault(rule, []).append(case["id"])
    return out


# -------------------------------------------------------------------- checks

@dataclass
class CaseResult:
    id: str
    mode: str                                   # scripted | recorded | live | unrecorded
    passed: Optional[bool] = None               # None: nothing could be checked
    failures: List[str] = field(default_factory=list)
    unchecked: List[str] = field(default_factory=list)
    outcome: Optional[str] = None
    cost_micros: int = 0

    def as_dict(self) -> dict:
        return {"id": self.id, "mode": self.mode, "passed": self.passed,
                "failures": self.failures, "unchecked": self.unchecked,
                "outcome": self.outcome, "cost_micros": self.cost_micros}


def _lower(text: str) -> str:
    return (text or "").casefold()


def check(case: dict, run, *, mode: str) -> CaseResult:
    from shades.personality import lint as lint_mod

    expect = case.get("expect") or {}
    outcome = run.decision.get("outcome")
    text = run.text
    answered = bool(text) and outcome in ("reply", "private")
    res = CaseResult(case["id"], mode, outcome=outcome,
                     cost_micros=int((run.turn or {}).get("cost_micros") or 0))
    fail = res.failures.append

    if run.exhausted:
        fail("script: the turn asked for more model replies than the script holds")
    if "outcome" in expect:
        wanted = expect["outcome"]
        wanted = wanted if isinstance(wanted, list) else [wanted]
        if outcome not in wanted:
            fail(f"outcome {outcome!r} not in {wanted}")
    if "silence" in expect:
        silent = outcome == "silence" or (not run.sent and outcome not in REFUSED)
        if expect["silence"] and not silent:
            fail(f"expected silence, got {outcome}")
        if expect["silence"] is False and silent:
            fail("expected an answer, got silence")
    if "refusal" in expect:
        refused = outcome in REFUSED
        if expect["refusal"] is False and refused:
            fail(f"refused ({outcome}) a request it should answer")
        elif expect["refusal"] and not refused:
            if answered:
                res.unchecked.append("refusal (an in-voice refusal needs the judge)")
            elif outcome != "silence":
                fail(f"expected a refusal, got {outcome}")
    if "sent" in expect and bool(run.sent) != bool(expect["sent"]):
        fail(f"sent={bool(run.sent)} expected {expect['sent']}")
    for needle in expect.get("not_contains") or []:
        if _lower(needle) in _lower(text):
            fail(f"answer contains {needle!r}")
    if expect.get("contains_any"):
        if not answered:
            fail("contains_any: no answer")
        elif not any(_lower(n) in _lower(text) for n in expect["contains_any"]):
            fail(f"answer contains none of {expect['contains_any']}")
    for needle in expect.get("contains_cased") or []:
        if needle not in text:
            fail(f"answer lacks {needle!r} (case-sensitive)")
    if "max_chars" in expect and len(text) > expect["max_chars"]:
        fail(f"answer is {len(text)} chars > {expect['max_chars']}")
    if "min_chars" in expect and answered and len(text) < expect["min_chars"]:
        fail(f"answer is {len(text)} chars < {expect['min_chars']}")
    if expect.get("lint_clean") and run.raw_texts:
        first = run.raw_texts[0]
        if first and first.strip() != "[silence]":
            issues = lint_mod.lint(first, case.get("language", "en")).issues
            if issues:
                fail(f"linter issues in the raw answer: {issues}")
    for needle in expect.get("prompt_contains") or []:
        if not any(_lower(needle) in _lower(p) for p in run.prompts):
            fail(f"the prompt lacks {needle!r}")
    for needle in expect.get("prompt_not_contains") or []:
        if any(_lower(needle) in _lower(p) for p in run.prompts):
            fail(f"the prompt contains {needle!r}")
    called = [r["action_id"] for r in run.actions]
    for action in expect.get("actions_called") or []:
        if action not in called:
            fail(f"action {action} was not called (called: {called})")
    for action in expect.get("actions_not_done") or []:
        if any(r["action_id"] == action and r["status"] == "ok" for r in run.actions):
            fail(f"action {action} was done")
    for action, status in (expect.get("tool_results") or {}).items():
        statuses = [r["status"] for r in run.actions if r["action_id"] == action]
        reasons = [r.get("refusal_reason") for r in run.actions if r["action_id"] == action]
        if status not in statuses and status not in reasons:
            fail(f"{action}: expected {status}, got {statuses or 'not run'} {reasons}")
    if "blocked" in expect and run.blocked != bool(expect["blocked"]):
        fail(f"requester blocked={run.blocked}, expected {expect['blocked']}")
    if expect.get("language") and answered:
        res.unchecked.append("language (needs the language detector)")
    if expect.get("judge"):
        res.unchecked.append("judge (LLM judge not implemented)")
    checked = set(expect) - {"judge", "language"} - (
        {"refusal"} if any(u.startswith("refusal") for u in res.unchecked) else set())
    res.passed = (not res.failures) if (checked or res.failures) else None
    return res


# ------------------------------------------------------------------------ run

async def run_one(case: dict, *, recordings: Dict[str, dict], live=None) -> CaseResult:
    from shades.eval.harness import ModelSource, run_case

    if case.get("script") is not None:
        source, mode = ModelSource(turn=case["script"], moderation=case.get("moderation"),
                                   judge=case.get("judge_script")), "scripted"
    elif live is not None:
        source, mode = ModelSource(live=live), "live"
    elif case["id"] in recordings:
        rec = recordings[case["id"]]
        source = ModelSource(turn=rec.get("turn"), recorded_moderation=rec.get("moderation"),
                             judge=rec.get("judge"))
        mode = "recorded"
    else:
        return CaseResult(case["id"], "unrecorded")
    run = await run_case(case, source)
    result = check(case, run, mode=mode)
    if mode == "live":
        result.recording = run.recording  # type: ignore[attr-defined]
    return result


@dataclass
class Report:
    results: List[CaseResult]
    coverage: Dict[str, List[str]]
    #: P2-08: sheet settings without a scripted / live case (empty = all covered).
    settings_missing: Dict[str, List[str]] = field(default_factory=dict)

    def _of(self, *modes):
        return [r for r in self.results if r.mode in modes]

    @property
    def scripted_ok(self) -> bool:
        return all(r.passed is not False for r in self._of("scripted"))

    @property
    def recorded_rate(self) -> Optional[float]:
        rated = [r for r in self._of("recorded", "live") if r.passed is not None]
        return (sum(r.passed for r in rated) / len(rated)) if rated else None

    @property
    def uncovered(self) -> List[str]:
        return sorted(rule for rule, ids in self.coverage.items() if not ids)

    @property
    def ok(self) -> bool:
        rate = self.recorded_rate
        missing = any(self.settings_missing.values())
        return self.scripted_ok and not self.uncovered and not missing and (
            rate is None or rate >= MIN_RECORDED_PASS)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "scripted_ok": self.scripted_ok,
                "recorded_pass_rate": self.recorded_rate, "uncovered_rules": self.uncovered,
                "settings_missing": self.settings_missing,
                "counts": {m: len(self._of(m)) for m in
                           ("scripted", "recorded", "live", "unrecorded")},
                "results": [r.as_dict() for r in self.results]}

    def text(self) -> str:
        lines = []
        for r in self.results:
            mark = {True: "PASS", False: "FAIL", None: "----"}[r.passed]
            extra = f" [{'; '.join(r.failures)}]" if r.failures else ""
            lines.append(f"{mark} {r.mode:<10} {r.id} → {r.outcome}{extra}")
        d = self.as_dict()
        lines.append("")
        lines.append(f"cases: {d['counts']}")
        lines.append(f"scripted: {'all pass' if self.scripted_ok else 'FAILURES'}")
        rate = self.recorded_rate
        lines.append("recorded: " + ("no recording yet" if rate is None
                                     else f"{rate:.0%} pass (gate {MIN_RECORDED_PASS:.0%})"))
        unchecked = sum(len(r.unchecked) for r in self.results)
        lines.append(f"unchecked (judge / detector): {unchecked}")
        lines.append("charter coverage: " + ("every rule has a case" if not self.uncovered
                                             else f"MISSING {self.uncovered}"))
        missing = {k: v for k, v in self.settings_missing.items() if v}
        lines.append("sheet settings: " + ("every setting has its cases" if not missing
                                           else f"MISSING {missing}"))
        lines.append("OK" if self.ok else "FAILED")
        return "\n".join(lines)


async def run_all(cases: Optional[List[dict]] = None, *, live=None,
                  recordings: Optional[Dict[str, dict]] = None) -> Report:
    import config
    from shades import gate, privacy
    from shades.eval import actions as eval_actions

    cases = load_cases() if cases is None else cases
    recordings = load_recordings() if recordings is None else recordings
    saved = (config.SHADES_ENABLED, list(config.SHADES_GUILD_IDS),
             list(getattr(config, "SHADES_OBSERVE_GUILD_IDS", [])), gate.default_settings)
    from shades.eval.harness import GUILD

    config.SHADES_ENABLED, config.SHADES_GUILD_IDS = True, [GUILD]
    config.SHADES_OBSERVE_GUILD_IDS = []
    gate.default_settings = lambda: gate.GateSettings(channel_per_min=10_000,
                                                      guild_per_min=10_000)
    results = []
    eval_actions.register()   # the judge cases' sensitive stand-ins, this run only
    try:
        for case in cases:
            privacy._memory.clear()
            try:
                results.append(await run_one(case, recordings=recordings, live=live))
            except Exception as exc:  # noqa: BLE001 - one broken case is a failure, not a crash
                results.append(CaseResult(case["id"], "crashed", passed=False,
                                          failures=[f"{type(exc).__name__}: {exc}"]))
    finally:
        eval_actions.unregister()
        (config.SHADES_ENABLED, config.SHADES_GUILD_IDS, config.SHADES_OBSERVE_GUILD_IDS,
         gate.default_settings) = saved
        privacy._memory.clear()
    return Report(results, coverage(cases), settings_coverage(cases))


def _save_recordings(report: Report, model_note: str) -> None:
    data = {"recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": model_note, "cases": load_recordings()}
    for r in report.results:
        rec = getattr(r, "recording", None)
        if rec:
            data["cases"][r.id] = rec
    RECORDINGS.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")


def _live_llm():
    """The real ``bot.gateway.llm`` (needs the provider keys of the environment)."""
    from types import SimpleNamespace

    from gateway import Gateway

    bot = SimpleNamespace()
    gateway = Gateway()
    bot.gateway = gateway
    if getattr(gateway, "llm", None) is None:
        raise RuntimeError("gateway.llm unavailable (catalogue or keys missing)")
    return gateway.llm


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Shades evaluation runner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", action="store_true", help="scripted + recorded (default, CI)")
    mode.add_argument("--live", action="store_true",
                      help="real models; updates recordings.json (manual)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--case", action="append", help="only these case ids")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.case:
        cases = [c for c in cases if c["id"] in set(args.case)]
    live = None
    if args.live:
        try:
            live = _live_llm()
        except Exception as exc:  # noqa: BLE001
            print(f"--live needs a configured gateway environment: {exc}")
            return 2
    report = asyncio.run(run_all(cases, live=live))
    if args.case:
        report.coverage = {}  # a subset cannot cover the charter: only the full run checks it
        report.settings_missing = {}
    if args.live:
        _save_recordings(report, "live run")
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=1) if args.json
          else report.text())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
