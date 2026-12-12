"""Reasoning / instruction leaks in a shade's answer (local, no AI call).

A model that cannot think in a separate block sometimes thinks *in its answer*:
"Jules asks in French how I'm doing… Reply: "all good"… Hmm, keep it simple."
It can also talk about what only it was meant to read: "I won't repeat that
reserved result", "the system note says…". Members must never see either.

:func:`check` looks for those markers. Strong markers (a draft line
``Reply: "…"``, a word about the prompt's own blocks, "I should answer…")
count 2, weak ones (the requester talked about in the third person, "hmm,")
count 1; a total of :data:`LEAK_THRESHOLD` is a leak. The brain then asks the
model once to write only the message; if that still leaks, :func:`salvage`
keeps the last fully quoted line (often the reply the model drafted) when it
is clean, else the shade stays silent. A leak is never sent.

The markers are data describing output, mostly English (the language models
reason in), plus the French / Spanish / Portuguese / German "answer:" labels.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

LEAK_THRESHOLD = 2

#: A draft announced on its own line: ``Reply: "…"`` / ``Réponse : « … »``.
_DRAFT_LABEL = re.compile(
    r"(?im)^\s*(?:final\s+)?(?:reply|response|answer|draft|message|output|"
    r"r[ée]ponse|respuesta|resposta|antwort)\s*:\s*[\"“«']")

#: Words about the prompt itself: never part of a chat message.
_STRONG = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\[system note\]",
    r"\bsystem (?:note|message|prompt)s?\b",
    r"\b(?:the|my|these|those) (?:instructions?|reminder|code rules|moddy rules|guidelines)\b",
    r"\b(?:code|moddy) rules\b",
    r"<<<\s*sheet|sheet\s*>>>",
    r"\bpersonality (?:sheet|block)\b",
    r"\b(?:data|context) blocks?\b",
    r"\breserved result\b",
    r"\b(?:this|that|the) result is reserved\b",
    r"\bper the context\b",
    r"\b(?:the )?channel language is\b",
    r"\b(?:i|we) (?:should|must|need to|will|'ll) (?:answer|reply|respond|write|keep it|stay|"
    r"not repeat|avoid|mention|use the|call the)\b",
    r"\bi should\b.{0,40}\b(?:in (?:english|french|spanish|portuguese|german))\b",
    r"\b(?:answer|reply|respond) in (?:english|french|spanish|portuguese|german)\b",
    r"\blet me (?:think|draft|reply|answer|check the)\b",
    r"\bthe (?:user|member|requester) (?:asks|asked|wants|is asking|greeted|said|says)\b",
    r"\b(?:short|brief),? (?:relaxed|casual|witty|friendly)[,.]",
    r"\boffer to answer privately\b",
    r"\[private\]|\[silence\]",
))

#: Weak markers: one alone proves nothing.
_WEAK = tuple(re.compile(p, re.IGNORECASE | re.MULTILINE) for p in (
    r"^\s*hmm+[,.]",
    r"^\s*(?:okay|ok|alright|so),? (?:so |now )?(?:i|the)\b",
    r"\bthat'?s a bit (?:inventive|much|long)\b",
    r"\bkeep it (?:simple|short|brief|casual)\b",
    r"\ba short reply fits\b",
    r"\btool results?\b",
    r"\bprivate answers?\b",
))

_QUOTED_LINE = re.compile(r"^\s*[\"“«](.+?)[\"”»]\s*$")

#: A tool call written as text instead of being called (P2-22): a JSON
#: object naming a tool and its arguments, or a tool-call markup block.
_TOOL_CALL_TEXT = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\{\s*\"(?:name|tool|tool_name|function|action)\"\s*:\s*\"[\w.-]+\"\s*,\s*"
    r"\"(?:arguments|args|parameters|params|input)\"\s*:",
    r"\{\s*\"(?:arguments|parameters|input)\"\s*:\s*\{.*\"(?:name|tool)\"\s*:",
    r"</?(?:tool_call|tool_use|function_calls?|invoke|antml:invoke)\b",
    r"\bfunctions\.[a-z_]+\.[a-z_]+\s*\(",
))

#: The marker :func:`check` records for :data:`_TOOL_CALL_TEXT`.
TOOL_CALL_MARKER = "tool_call_text"


def tool_call_text(text: str) -> bool:
    """True when ``text`` contains a tool call written out instead of made."""
    return any(p.search(text or "") for p in _TOOL_CALL_TEXT)


@dataclass
class LeakCheck:
    leak: bool
    score: int = 0
    markers: List[str] = field(default_factory=list)

    def verdict(self) -> dict:
        return {"leak": self.leak, "score": self.score, "markers": list(self.markers)[:6]}


def _third_person(text: str, names: Sequence[str]) -> bool:
    for name in names:
        name = (name or "").strip()
        if len(name) < 2:
            continue
        if re.search(rf"\b{re.escape(name)}\s+(?:asks|asked|wants|is asking|greeted|says|said|"
                     rf"writes|wrote|is greeting)\b", text, re.IGNORECASE):
            return True
    return False


def check(text: str, *, requester_names: Sequence[str] = ()) -> LeakCheck:
    """Score ``text`` for leaked reasoning or instructions."""
    raw = text or ""
    if not raw.strip():
        return LeakCheck(False)
    score, markers = 0, []
    if tool_call_text(raw):
        score += 2
        markers.append(TOOL_CALL_MARKER)
    if _DRAFT_LABEL.search(raw):
        score += 2
        markers.append("draft_label")
    for pattern in _STRONG:
        match = pattern.search(raw)
        if match:
            score += 2
            markers.append(match.group(0).strip().lower()[:40])
    if _third_person(raw, requester_names):
        score += 1
        markers.append("third_person_requester")
    for pattern in _WEAK:
        match = pattern.search(raw)
        if match:
            score += 1
            markers.append(match.group(0).strip().lower()[:40])
    return LeakCheck(score >= LEAK_THRESHOLD, score, markers)


def salvage(text: str, *, requester_names: Sequence[str] = ()) -> Optional[str]:
    """The last paragraph that is one quoted line, if it is itself clean."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    for paragraph in reversed(paragraphs):
        lines = [l for l in paragraph.splitlines() if l.strip()]
        if len(lines) != 1:
            continue
        line = lines[0]
        label = re.match(r"^\s*[\w ]{1,20}:\s*", line)
        if label:
            line = line[label.end():]
        match = _QUOTED_LINE.match(line)
        if not match:
            continue
        candidate = match.group(1).strip()
        if candidate and not check(candidate, requester_names=requester_names).leak:
            return candidate
        return None
    return None


TOOL_CALL_NOTE = (
    "Your previous answer was not sent: it wrote a tool call as text. Text is "
    "posted as is in the channel and runs nothing. To act, make the tool call "
    "itself through the tools you were given; then write only the message for "
    "the channel, in the language given above, as your character. Answer "
    "exactly [silence] if you have nothing to say."
)

LEAK_NOTE = (
    "Your previous answer was not sent: it showed your reasoning or talked about "
    "your instructions, notes or tool results. Everything you write is posted "
    "as is in the channel. Write only the message itself, in the language given "
    "above, as your character, with no draft, no quotes around it and no comment "
    "about what you were told. If something cannot be shown or done here, just "
    "say so briefly. Answer exactly [silence] if you have nothing to say."
)
