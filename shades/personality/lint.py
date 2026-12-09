"""Minimal output linter (PLAN §3.2 d, §3.6, §14.2) — local, no AI call.

:func:`lint` fixes what can be fixed locally (assistant openers, service /
meta / flattery sentences, filler closers, exclamation and emoji excess,
em-dash series, markdown in a chat) and says when that is not enough
(``needs_regen``): the brain then regenerates **once** with a correction note.

The phrase lists are per language (``tics.json``): they are data describing
the output, not instructions. A single tic proves nothing — only service and
flattery formulas are removed on sight; the rest is about frequency.

The full linter (character drift, regular lengths, sheet ``never_says``) is
P2-08.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Tuple

TICS_PATH = Path(__file__).with_name("tics.json")
LANGUAGES = ("fr", "en", "es", "pt", "de")

#: Unicode emojis (pictographs, symbols, dingbats). Regional indicators (flags)
#: are not counted.
_EMOJI = re.compile(
    "[\U0001F300-\U0001F5FF\U0001F600-\U0001F64F\U0001F680-\U0001F6FF"
    "\U0001F900-\U0001F9FF\U0001FA70-\U0001FAFF☀-⛿✀-➿]"
    "[️\U0001F3FB-\U0001F3FF]*"
)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+", re.MULTILINE)
_HEADING = re.compile(r"^\s*#{1,6}\s+", re.MULTILINE)
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_SENTENCE = re.compile(r"[^.!?…]+(?:[.!?…]+|$)\s*")
_EXCL_RUN = re.compile(r"!{2,}")
_CODE_FENCE = "```"

#: Emojis kept per message by the sheet's policy.
EMOJI_BUDGET = {"never": 0, "rarely": 1, "freely": 4}


@dataclass
class LintResult:
    text: str
    issues: List[str] = field(default_factory=list)
    needs_regen: bool = False

    def verdict(self) -> Dict:
        return {"issues": list(self.issues), "needs_regen": self.needs_regen}


@lru_cache(maxsize=1)
def _tics() -> Dict[str, Dict[str, Tuple[str, ...]]]:
    raw = json.loads(TICS_PATH.read_text(encoding="utf-8"))
    return {lang: {k: tuple(v) for k, v in raw[lang].items()} for lang in LANGUAGES}


def _norm_quotes(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'")


def _lists(language: str) -> Dict[str, Tuple[str, ...]]:
    """The language's lists, plus English (models fall back to English tics)."""
    tics = _tics()
    own = tics.get(language) or tics["en"]
    if language == "en":
        return own
    en = tics["en"]
    return {k: own.get(k, ()) + en.get(k, ()) for k in ("openers", "sentences", "closers")}


def _contains(sentence: str, phrases: Tuple[str, ...]) -> bool:
    low = sentence.lower()
    return any(p in low for p in phrases)


def _strip_openers(text: str, openers: Tuple[str, ...]) -> Tuple[str, bool]:
    changed = False
    again = True
    while again:
        again = False
        stripped = text.lstrip()
        low = stripped.lower()
        for opener in openers:
            if low.startswith(opener):
                text = stripped[len(opener):].lstrip(" ,.!")
                changed = again = True
                break
    if changed and text:
        text = text[0].upper() + text[1:]
    return text, changed


def _sentences(line: str) -> List[str]:
    return [m.group(0) for m in _SENTENCE.finditer(line) if m.group(0).strip()]


def _outside_code(text: str):
    """Yield (is_code, segment) so code blocks are never rewritten."""
    parts = text.split(_CODE_FENCE)
    for i, part in enumerate(parts):
        yield i % 2 == 1, part


def _rejoin(segments: List[Tuple[bool, str]]) -> str:
    return _CODE_FENCE.join(seg for _, seg in segments)


def lint(text: str, language: str = "en", *, long_request: bool = False,
         emojis: str = "rarely") -> LintResult:
    """Fix ``text`` locally; ``needs_regen`` when a local fix is not enough."""
    original = (text or "").strip()
    if not original:
        return LintResult("", [], False)
    lists = _lists(language if language in LANGUAGES else "en")
    issues: List[str] = []
    needs_regen = False
    segments = list(_outside_code(_norm_quotes(original)))

    out: List[Tuple[bool, str]] = []
    for idx, (is_code, seg) in enumerate(segments):
        if is_code:
            out.append((is_code, seg))
            continue
        if idx == 0:
            seg, changed = _strip_openers(seg, lists["openers"])
            if changed:
                issues.append("opener")
        # Sentences carrying a service / meta / flattery formula.
        lines = []
        for line in seg.split("\n"):
            kept = [s for s in _sentences(line) if not _contains(s, lists["sentences"])]
            if len(kept) != len(_sentences(line)):
                if "service_or_meta" not in issues:
                    issues.append("service_or_meta")
            lines.append("".join(kept).rstrip() if kept or not line.strip() else None)
        seg = "\n".join(l for l in lines if l is not None)
        # Markdown in a chat.
        if not long_request:
            if _HEADING.search(seg):
                seg = _HEADING.sub("", seg)
                issues.append("heading")
            if _BOLD.search(seg):
                seg = _BOLD.sub(lambda m: m.group(1) or m.group(2), seg)
                issues.append("bold")
            if len(_BULLET.findall(seg)) >= 2:
                seg = _BULLET.sub("", seg)
                issues.append("bullets")
                needs_regen = True
        out.append((is_code, seg))

    # Filler closer: the last sentence of the last prose segment.
    for pos in range(len(out) - 1, -1, -1):
        is_code, seg = out[pos]
        if is_code:
            continue
        lines = seg.rstrip().split("\n")
        last = _sentences(lines[-1]) if lines else []
        if last and _contains(last[-1], lists["closers"]) and (len(last) > 1 or len(lines) > 1
                                                                or pos > 0):
            last = last[:-1]
            lines[-1] = "".join(last).rstrip()
            out[pos] = (is_code, "\n".join(lines).rstrip())
            issues.append("closer")
        elif last and _contains(last[-1], lists["closers"]):
            issues.append("closer")
            needs_regen = True  # the whole message is filler
        break

    result = _rejoin(out)

    # Punctuation and emojis (outside code blocks).
    prose = [(c, s) for c, s in _outside_code(result)]
    fixed = []
    budget = EMOJI_BUDGET.get(emojis, 1)
    seen_emojis = 0
    for is_code, seg in prose:
        if not is_code:
            if _EXCL_RUN.search(seg):
                seg = _EXCL_RUN.sub("!", seg)
                issues.append("exclamation_run")
            if seg.count("!") > 2:
                first = seg.index("!")
                seg = seg[: first + 1] + seg[first + 1:].replace("!", ".")
                issues.append("exclamations")

            def _emoji(m):
                nonlocal seen_emojis
                seen_emojis += 1
                return m.group(0) if seen_emojis <= budget else ""
            new = _EMOJI.sub(_emoji, seg)
            if new != seg:
                seg = re.sub(r"[ \t]{2,}", " ", new)
                issues.append("emojis")
            if seg.count("—") >= 3:
                seg = seg.replace(" — ", ", ").replace("—", ", ")
                issues.append("em_dashes")
        fixed.append((is_code, seg))
    result = _rejoin(fixed).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)

    if not result.strip(" .,;:!?…\n"):
        result = ""
        needs_regen = True
        issues.append("nothing_left")
    return LintResult(result, list(dict.fromkeys(issues)), needs_regen)
