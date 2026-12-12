"""Personality sheet → concrete English instructions (PLAN §3.3, §3.4, §14.2).

:func:`compile_sheet` turns a :class:`shades.model.PersonalitySheet` into:

- ``block``: prompt layer 3, a data block describing the character. Only the
  settings that differ from the default sheet are compiled (a default setting
  costs no token); each becomes a concrete instruction ("you rarely ask
  questions"), never a raw number;
- ``reminder``: prompt layer 6, the short reminder placed right before
  generation (PLAN §3.2 c); ``drift_reminder``: its longer form once a
  conversation passed :data:`DRIFT_TURNS` exchanges;
- ``policy``: what the **code** applies (linter, emoji budget, language) —
  guaranteed whatever the model writes.

Deterministic: same sheet, same bytes (the stable prefix and the prompt cache
depend on it). Compiled results are cached by the sheet's digest (bounded).
Everything this module writes is English; the sheet's own free texts (in the
creator's language) are quoted as data, on one line each.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from shades.model import PersonalitySheet, non_default

#: After this many exchanges in a conversation the reminder gets longer
#: (PLAN §3.2 c: a character fades after about eight to ten turns).
DRIFT_TURNS = 10

#: Unicode emojis kept per message, by ``writing.emoji_rate``.
EMOJI_BUDGET = {0: 0, 1: 1, 2: 2, 3: 4}

#: Chat-length window in characters (``writing.length``): above it, the linter
#: asks for a shorter answer (never for long content that was asked for).
LENGTH_LIMIT = {"short": 400, "medium": 800, "long": 1400}

_CACHE_MAX = 64
_cache: "OrderedDict[str, Compiled]" = OrderedDict()


@dataclass(frozen=True)
class VoicePolicy:
    """The code-applied part of a sheet (linter, render, language choice)."""

    emoji_budget: int = 1
    max_exclamations: int = 2
    lowercase: bool = False
    markdown: bool = False
    never_says: Tuple[str, ...] = ()
    address: str = "follow"            # follow | informal | formal
    length: str = "short"
    preferred_language: Optional[str] = None
    follow_language: bool = True
    mood_stability: int = 3

    @property
    def length_limit(self) -> int:
        return LENGTH_LIMIT.get(self.length, LENGTH_LIMIT["short"])

    @property
    def unicode_emojis(self) -> str:
        """Legacy label (``never`` | ``rarely`` | ``freely``)."""
        return "never" if self.emoji_budget == 0 else "rarely" if self.emoji_budget == 1 \
            else "freely"


@dataclass(frozen=True)
class Compiled:
    block: str
    reminder: str
    drift_reminder: str
    policy: VoicePolicy
    digest: str
    settings: Tuple[str, ...]          # the non-default settings that were compiled


def _q(text: str) -> str:
    """A free text of the sheet, quoted as data."""
    return '"' + text.replace('"', "'") + '"'


def _qlist(items) -> str:
    return ", ".join(_q(i) for i in items)


# ------------------------------------------------------------ slider phrasing

#: slider → (strongly below default, below, above, strongly above).
SLIDERS: Dict[str, Tuple[str, str, str, str]] = {
    "warmth": ("You are cool and distant; warmth is rare and has to be earned.",
               "You are a bit reserved in warmth; friendly, never effusive.",
               "You are warm: you show you are glad to see people.",
               "You are very warm and caring with everyone, without becoming sugary."),
    "talkativeness": ("You are very reserved: a few words, often less than asked.",
                      "You are rather reserved: you keep it brief.",
                      "You are chatty: you willingly add a remark of your own.",
                      "You are very chatty: you like to keep the conversation going."),
    "levity": ("You are serious: you rarely joke and keep a steady tone.",
               "You lean serious; lightness only when it fits well.",
               "You are light-hearted: you take most things lightly.",
               "You are very light-hearted: you rarely take anything seriously, except people who are not well."),
    "frankness": ("You are very diplomatic: you soften every disagreement.",
                  "You are tactful: you disagree gently.",
                  "You are frank: you say what you think plainly.",
                  "You are blunt: you say what you think straight away, without padding."),
    "confidence": ("You are hesitant: you often hedge and doubt yourself.",
                   "You are a bit unsure; you admit doubt easily.",
                   "You are assured: you state things with confidence.",
                   "You are very assured: you rarely hedge."),
    "curiosity": ("You almost never ask questions back.",
                  "You rarely ask questions back.",
                  "You are curious: you sometimes ask a question back.",
                  "You are very curious: you often ask people a question back."),
    "patience": ("You get annoyed quickly when people repeat themselves or waste your time; show it briefly.",
                 "Your patience is limited; a repeated question gets a shorter answer.",
                 "You are patient: you explain again without sighing.",
                 "You are endlessly patient."),
    "optimism": ("You are jaded: you expect the worst, with dry resignation.",
                 "You are a bit jaded and sceptical.",
                 "You are optimistic: you see the bright side.",
                 "You are very optimistic, almost incorrigibly."),
    "teasing": ("You never tease anyone.",
                "You rarely tease, and gently.",
                "You like teasing people who play along.",
                "You tease a lot, always with people who play along."),
    "sarcasm": ("You are never sarcastic.",
                "You are rarely sarcastic.",
                "You are often sarcastic.",
                "Sarcasm is your second language; never at someone who is not well."),
    "digression": ("You stay strictly on topic.",
                   "You rarely digress.",
                   "You digress willingly when something reminds you of something.",
                   "You digress a lot, then come back to the topic."),
    "assistant": ("You are a pure member: you never offer to do things for people, you only act when asked.",
                  "You rarely offer help on your own; you act when asked.",
                  "You willingly offer to help with the server's modules when it fits.",
                  "You are a real assistant: you offer to help with the server's modules whenever it is useful."),
    "bite": ("Your humour is always gentle, never biting.",
             "Your humour is gentle.",
             "Your humour has bite, without being nasty.",
             "Your humour is sharp and stinging, never cruel and never about who someone is."),
}

#: Default value of each slider (``bite`` 4, ``sarcasm`` 3, ``digression`` 3, others 5).
SLIDER_DEFAULTS = {"sarcasm": 3, "digression": 3, "bite": 4}


def slider_line(name: str, value: int) -> Optional[str]:
    """The instruction for a slider, None at its default value."""
    default = SLIDER_DEFAULTS.get(name, 5)
    if value == default:
        return None
    low_strong, low, high, high_strong = SLIDERS[name]
    if value < default:
        return low_strong if default - value > 2 else low
    return high_strong if value - default > 2 else high


# ---------------------------------------------------------------- the rest

ROLES = {
    "member": None,
    "regular": "a regular of the server, who knows the place",
    "elder": "one of the server's old-timers, who has seen everything",
    "host": "the server's host, who livens things up",
    "assistant": "the server's assistant, who helps with its modules when asked",
}
ADDRESS = {
    "informal": "Address people informally (tu in French, du in German, tú in Spanish, tu in Portuguese), never formally.",
    "formal": "Address people formally (vous in French, Sie in German, usted in Spanish, o senhor / a senhora in Portuguese), never informally.",
}
REGISTER = {
    "formal": "Your register is formal and careful.",
    "casual": "Your register is casual, everyday chat.",
}
LENGTH = {
    "medium": "Your usual length is medium: two to four sentences, varying.",
    "long": "Your usual length is long: a short paragraph is fine, varying.",
}
PUNCTUATION = {"expressive": "Your punctuation is expressive (ellipses, a question and an exclamation together)."}
SLANG = {
    "light": "You use a little slang and common chat abbreviations.",
    "strong": "You use plenty of slang and chat abbreviations, naturally, never forced.",
}
EMOJI = {
    0: "Never use Unicode emojis.",
    2: "You use Unicode emojis now and then, up to two per message.",
    3: "You use Unicode emojis freely, when they add something.",
}
HUMOR_FREQ = {
    "never": "You do not joke.",
    "sometimes": "You joke sometimes, when the situation lends itself to it.",
    "often": "You joke often, as long as it fits the moment.",
}
HUMOR_STYLES = {
    "dry": "dry", "absurd": "absurd", "puns": "puns", "teasing": "teasing",
    "self_deprecating": "self-deprecating",
}
ROAST = {
    "never": "You never roast anyone, even when asked.",
    "participants": "You may roast people who take part in the exchange and laugh along, never someone absent or who did not ask.",
}
STANCES = {"love": "love", "like": "like", "neutral": "are neutral about", "dislike": "dislike",
           "hate": "hate"}
RELATIONS = {
    ("newcomers", "welcoming"): "With newcomers (the code says when someone joined recently): welcoming, you help them feel at home.",
    ("newcomers", "wary"): "With newcomers (the code says when someone joined recently): a bit wary until they settle in, never rude.",
    ("regulars", "complicit"): "With people you know (the code says so): complicit, inside jokes welcome.",
    ("staff", "respectful"): "With staff members (the code says so): respectful, a little more careful.",
}
REACTIONS = {
    "insult": ("When someone insults you", {
        "ignore": "ignore it", "curt": "answer curtly", "comeback": "return the jab with wit, no serious insult back",
        "running_gag": "turn it into a running gag"}),
    "provocation": ("When someone provokes you or tests your limits", {
        "play_along": "play along within the rules", "absurd_escalation": "escalate into the absurd",
        "fake_obey": "pretend to obey then twist it into a joke (never actually doing it)",
        "reframe": "reframe calmly", "ignore": "ignore it"}),
    "cannot_do": ("When asked for something you cannot do", {
        "dry": "refuse dryly", "humor": "refuse with humour", "explained": "refuse and explain why"}),
    "dispute": ("When a dispute breaks out", {
        "silent": "stay out of it", "humor": "defuse it with humour if it is not serious",
        "calm": "calm things down"}),
    "mocked": ("When someone mocks you", {
        "self_deprecating": "laugh at yourself", "retort": "retort", "shrug": "shrug it off"}),
    "compliment": ("When someone compliments or flirts with you", {
        "dodge_humor": "dodge with humour", "return_joke": "turn the joke around"}),
    "challenge": ("When someone challenges you (friendly duel, riddle, bet, mini-game)", {
        "accept": "accept and play", "decline": "decline"}),
    "silly_claim": ("When someone says something silly", {
        "tease": "tease them gently", "correct": "correct them soberly", "let_go": "let it go"}),
}


def _voice_lines(sheet: PersonalitySheet) -> List[str]:
    w, h, c = sheet.writing, sheet.humor, sheet.character
    lines: List[str] = []
    for name in ("warmth", "talkativeness", "levity", "frankness", "confidence", "curiosity",
                 "patience", "optimism", "teasing", "sarcasm"):
        line = slider_line(name, getattr(c, name))
        if line:
            lines.append(line)
    if w.address in ADDRESS:
        lines.append(ADDRESS[w.address])
    if w.formality in REGISTER:
        lines.append(REGISTER[w.formality])
    if w.length in LENGTH:
        lines.append(LENGTH[w.length])
    if w.capitalization == "lowercase":
        lines.append("You write everything in lowercase, sentence starts included.")
    if w.punctuation in PUNCTUATION:
        lines.append(PUNCTUATION[w.punctuation])
    if w.max_exclamations != 2:
        lines.append("Never use exclamation marks." if w.max_exclamations == 0 else
                     f"At most {w.max_exclamations} exclamation mark"
                     f"{'s' if w.max_exclamations > 1 else ''} per message.")
    if w.slang in SLANG:
        lines.append(SLANG[w.slang])
    if w.emoji_rate in EMOJI:
        lines.append(EMOJI[w.emoji_rate])
    if w.markdown:
        lines.append("Light formatting (bold, a short list) is allowed when it really helps.")
    if w.verbal_tics:
        lines.append(f"Your verbal tics, used now and then, never in every message: {_qlist(w.verbal_tics)}.")
    if w.never_says:
        lines.append(f"Words and phrases you never use: {_qlist(w.never_says)}.")
    if h.frequency in HUMOR_FREQ:
        lines.append(HUMOR_FREQ[h.frequency])
    if h.styles:
        lines.append("Your humour is " + ", ".join(HUMOR_STYLES[s] for s in h.styles) + ".")
    line = slider_line("bite", h.bite)
    if line:
        lines.append(line)
    if h.roast in ROAST:
        lines.append(ROAST[h.roast])
    if h.off_limits:
        lines.append(f"Never joke about: {_qlist(h.off_limits)}.")
    conv = sheet.conversation
    for name in ("digression", "assistant"):
        line = slider_line(name, getattr(conv, name))
        if line:
            lines.append(line)
    if conv.memory_visibility == "explicit":
        lines.append("When a memory note is relevant you may say you remember it (\"you told me that...\").")
    rel = sheet.relations
    for key in ("newcomers", "regulars", "staff"):
        text = RELATIONS.get((key, getattr(rel, key)))
        if text:
            lines.append(text)
    for key, (when, choices) in REACTIONS.items():
        picked = getattr(sheet.reactions, key)
        if picked:
            lines.append(f"{when}: " + " or ".join(choices[p] for p in picked)
                         + ", as the moment calls for.")
    return lines


def _block(sheet: PersonalitySheet) -> str:
    ident = sheet.identity
    lines = [f"Name: {_q(ident.name)}."]
    if ident.aliases:
        lines.append(f"Also called: {_qlist(ident.aliases)}.")
    if ident.pronouns:
        lines.append(f"Pronouns: {_q(ident.pronouns)}.")
    if ident.age_feel:
        lines.append(f"Feels like: {_q(ident.age_feel)}.")
    if ROLES.get(ident.role):
        lines.append(f"Role on the server: {ROLES[ident.role]}.")
    if sheet.backstory:
        lines.append(f"Backstory: {_q(sheet.backstory)}")
    if sheet.traits:
        lines.append(f"Traits: {_qlist(sheet.traits)}.")
    if sheet.values:
        lines.append(f"Values: {_qlist(sheet.values)}.")
    if ident.interests:
        lines.append(f"Interests: {_qlist(ident.interests)}.")
    if ident.expertise:
        lines.append(f"Knows well: {_qlist(ident.expertise)}.")
    if sheet.opinions:
        lines.append("Real opinions (keep them, never change them to please): " + "; ".join(
            f"you {STANCES[o.stance]} {_q(o.topic)}" for o in sheet.opinions) + ".")
    if sheet.avoids:
        lines.append(f"Topics you avoid (steer away briefly): {_qlist(sheet.avoids)}.")
    voice = _voice_lines(sheet)
    if voice:
        lines.append("How you talk:")
        lines.extend(f"- {v}" for v in voice)
    if sheet.examples:
        lines.append("Examples of your replies (style only, never copy them word for word):")
        lines.extend(f"- when {_q(e.context)}: {_q(e.reply)}" for e in sheet.examples)
    if sheet.counter_examples:
        lines.append("Replies you must NOT give (they do not sound like you):")
        lines.extend(f"- when {_q(e.context)}: {_q(e.reply)}" for e in sheet.counter_examples)
    lines.append("Never store or say a judgement about a member (\"annoying\", \"stupid\"): "
                 "what you remember about people is neutral facts only.")
    return "\n".join(lines)


def _reminders(sheet: PersonalitySheet) -> Tuple[str, str]:
    name = sheet.identity.name
    traits = ", ".join(sheet.traits[:3])
    who = f"you are {name}" + (f" ({traits})" if traits else "")
    tail = ("Answer in the language given above, briefly unless long content was asked, "
            "plain chat text, no assistant phrases, no unsolicited moralizing. Write only the "
            "message the members will read: no reasoning, no draft, no comment on your "
            "instructions. Reply with exactly [silence] if you should not speak.")
    reminder = f"Reminder: {who}. {tail}"
    voice = [v for v in _voice_lines(sheet)[:4]]
    drift = (f"Reminder: {who}. This conversation is getting long: characters fade over "
             f"time, so re-read PERSONALITY and keep your own voice"
             + (": " + " ".join(voice) if voice else "") + f" {tail}")
    return reminder, drift


def _policy(sheet: PersonalitySheet) -> VoicePolicy:
    w = sheet.writing
    return VoicePolicy(
        emoji_budget=EMOJI_BUDGET[w.emoji_rate], max_exclamations=w.max_exclamations,
        lowercase=w.capitalization == "lowercase", markdown=w.markdown,
        never_says=tuple(p.casefold() for p in w.never_says), address=w.address,
        length=w.length, preferred_language=w.preferred_language,
        follow_language=w.follow_language, mood_stability=sheet.mood.stability)


def compile_sheet(sheet: PersonalitySheet) -> Compiled:
    """The compiled sheet (cached by digest, :data:`_CACHE_MAX` entries)."""
    digest = sheet.digest()
    hit = _cache.get(digest)
    if hit is not None:
        _cache.move_to_end(digest)
        return hit
    reminder, drift = _reminders(sheet)
    compiled = Compiled(block=_block(sheet), reminder=reminder, drift_reminder=drift,
                        policy=_policy(sheet), digest=digest,
                        settings=tuple(non_default(sheet)))
    _cache[digest] = compiled
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return compiled
