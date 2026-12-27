"""Recruitment rules: positions, their forms, who may decide, what an answer is.

Pure: no Discord, no database, no translation. The module stores what
:func:`normalize_config` returns; the bot, the web form and the dashboard all
rely on the same limits (the backend and the dashboard mirror them).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from core.recruitment.requirements import from_conditions, normalize_requirements

MAX_POSITIONS = 10
MAX_SECTIONS = 10
MAX_QUESTIONS = 10
MAX_CHOICES = 10
MAX_ROLES = 5
MAX_ADMIN_ROLES = 5

MAX_NAME = 45
MAX_SLUG = 40
MAX_DESCRIPTION = 200
MAX_HELP = 200
MAX_PLACES = 999
MAX_SECTION_TITLE = 45
MAX_SECTION_DESCRIPTION = 200
MAX_QUESTION = 100
MAX_CHOICE = 80
MAX_SHORT_ANSWER = 200
MAX_LONG_ANSWER = 1000
MAX_NUMBER_LENGTH = 15
MAX_REASON = 1000

MAX_PANEL_TITLE = 100
MAX_PANEL_DESCRIPTION = 800
MAX_BUTTON_LABEL = 40
MAX_PLACEHOLDER = 100
MAX_IMAGE_URL = 500

#: A question has a type, and a ``format`` for the types that come in several shapes.
QUESTION_TYPES = ("text", "number", "choice", "yes_no", "date", "scale", "link")
FORMATS = {"text": ("long", "short"), "choice": ("single", "multiple"),
           "date": ("date", "time", "datetime")}
#: Types of the first version of the forms -> type and format.
_OLD_TYPES = {"short": ("text", "short"), "long": ("text", "long"),
              "single": ("choice", "single"), "multiple": ("choice", "multiple")}
DEFAULT_QUESTION_TYPE = "text"
DEFAULT_SCALE = 5
SCALE_BOUNDS = (3, 10)
MAX_SCALE_LABEL = 40
MAX_MIN_LENGTH = 500          # characters a text answer may be asked for
MAX_NUMBER = 10 ** 12
MAX_LINK = 500
YES_NO = ("yes", "no")

PANEL_STYLES = ("buttons", "select")
#: Days a decided application is kept; 0 keeps it for ever.
RETENTION_CHOICES = (30, 90, 180, 365, 0)
DEFAULT_RETENTION_DAYS = 180
#: Days before an application nobody decided is closed; 0 = never.
PENDING_CHOICES = (0, 30, 60, 90, 180)
DEFAULT_PENDING_DAYS = 90

_POSITION_ID = re.compile(r"^p_[0-9a-f]{8}$")
_GRADE_ID = re.compile(r"^g_[0-9a-f]{8}$")
_NUMBER = re.compile(r"^-?\d+([.,]\d+)?$")
_LINK = re.compile(r"^https?://[^\s/]+\.\S+$", re.IGNORECASE)
_DATES = {"date": (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "%Y-%m-%d"),
          "time": (re.compile(r"^\d{2}:\d{2}$"), "%H:%M"),
          "datetime": (re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"), "%Y-%m-%dT%H:%M")}


# --------------------------------------------------------------------------- #
# Small cleaners
# --------------------------------------------------------------------------- #

def _line(value: Any, limit: int) -> str:
    """One trimmed line, capped."""
    return " ".join(str(value or "").split())[:limit]


def _text(value: Any, limit: int) -> str:
    """Trimmed text keeping its line breaks, capped."""
    return str(value or "").replace("\r\n", "\n").strip()[:limit]


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


def _ids(value: Any, cap: int) -> List[int]:
    out: List[int] = []
    for item in value if isinstance(value, list) else []:
        number = _int(item)
        if number and number not in out:
            out.append(number)
    return out[:cap]


def new_position_id() -> str:
    return f"p_{secrets.token_hex(4)}"


def slugify(name: str) -> str:
    """The position's name as it appears in the application link."""
    plain = unicodedata.normalize("NFKD", str(name or ""))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug[:MAX_SLUG].strip("-")


def unique_slug(slug: str, taken: Iterable[str]) -> str:
    base = slug or "poste"
    taken = set(taken)
    candidate, n = base, 2
    while candidate in taken:
        suffix = f"-{n}"
        candidate = base[:MAX_SLUG - len(suffix)].rstrip("-") + suffix
        n += 1
    return candidate


def parse_date(value: Any) -> Optional[datetime]:
    """An ISO 8601 date as an aware UTC datetime, else ``None``."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _iso(value: Any) -> Optional[str]:
    date = parse_date(value)
    return date.isoformat() if date else None


def expired(position: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Past its automatic closing date."""
    date = parse_date(position.get("closes_at"))
    return bool(date and date <= (now or datetime.now(timezone.utc)))


def valid_image_url(value: Any) -> Optional[str]:
    url = str(value or "").strip()
    if not url or len(url) > MAX_IMAGE_URL or not url.lower().startswith("https://"):
        return None
    return None if any(c.isspace() for c in url) else url


# --------------------------------------------------------------------------- #
# The form
# --------------------------------------------------------------------------- #

def normalize_choices(raw: Any) -> List[str]:
    """A list, or one choice per line: trimmed, unique, capped."""
    if isinstance(raw, str):
        raw = raw.splitlines()
    out: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        choice = _line(item, MAX_CHOICE)
        if choice and choice not in out:
            out.append(choice)
    return out[:MAX_CHOICES]


def _bound(value: Any, low: int, high: int) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def normalize_question(raw: Any) -> Optional[Dict[str, Any]]:
    """One question, or ``None`` when it has no text. A choice question with
    fewer than two choices falls back to a text answer.

    ``min`` / ``max`` mean: characters of a text (min only), bounds of a number,
    how many choices of a multiple choice, the last step of a scale (max only).
    """
    if isinstance(raw, str):
        raw = {"label": raw}
    if not isinstance(raw, dict):
        return None
    label = _line(raw.get("label"), MAX_QUESTION)
    if not label:
        return None
    kind, shape = _OLD_TYPES.get(raw.get("type"), (raw.get("type"), raw.get("format")))
    if kind not in QUESTION_TYPES:
        kind = DEFAULT_QUESTION_TYPE
    choices = normalize_choices(raw.get("choices")) if kind == "choice" else []
    if kind == "choice" and len(choices) < 2:
        kind, choices = DEFAULT_QUESTION_TYPE, []
    formats = FORMATS.get(kind)
    shape = (shape if shape in formats else formats[0]) if formats else None
    low = high = None
    if kind == "text":
        low = _bound(raw.get("min"), 1, MAX_SHORT_ANSWER if shape == "short" else MAX_MIN_LENGTH)
    elif kind == "number":
        low = _bound(raw.get("min"), -MAX_NUMBER, MAX_NUMBER)
        high = _bound(raw.get("max"), -MAX_NUMBER, MAX_NUMBER)
    elif shape == "multiple":
        low = _bound(raw.get("min"), 1, len(choices))
        high = _bound(raw.get("max"), 1, len(choices))
    elif kind == "scale":
        high = _bound(raw.get("max"), *SCALE_BOUNDS) or DEFAULT_SCALE
    if low is not None and high is not None and low > high:
        high = None
    scale = kind == "scale"
    return {"label": label, "type": kind, "format": shape,
            "help": _line(raw.get("help"), MAX_HELP),
            "required": raw.get("required") is not False, "choices": choices,
            "min": low, "max": high,
            "low": _line(raw.get("low"), MAX_SCALE_LABEL) if scale else "",
            "high": _line(raw.get("high"), MAX_SCALE_LABEL) if scale else ""}


def normalize_section(raw: Any) -> Optional[Dict[str, Any]]:
    """One step of a form. Kept while it has a title, even without questions:
    the panel creates the section first, then its questions."""
    if not isinstance(raw, dict):
        return None
    title = _line(raw.get("title"), MAX_SECTION_TITLE)
    if not title:
        return None
    stored = raw.get("questions")
    questions = [q for q in map(normalize_question, stored if isinstance(stored, list) else []) if q]
    return {"title": title,
            "description": _text(raw.get("description"), MAX_SECTION_DESCRIPTION),
            "questions": questions[:MAX_QUESTIONS]}


def normalize_sections(raw: Any) -> List[Dict[str, Any]]:
    sections = [s for s in map(normalize_section, raw if isinstance(raw, list) else []) if s]
    return sections[:MAX_SECTIONS]


def form_sections(position: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The steps a candidate is shown: those with at least one question."""
    return [s for s in position.get("sections") or [] if s.get("questions")]


def form_version(sections: Sequence[Dict[str, Any]],
                 requirements: Sequence[Dict[str, Any]] = ()) -> str:
    """Changes whenever what is asked changes: answers are never matched
    against questions the candidate did not read."""
    asked: List[Any] = [[s["title"], [[q["label"], q["type"], q["format"], q["required"],
                                       q["choices"], q["min"], q["max"]]
                                      for q in s["questions"]]] for s in sections]
    if requirements:
        asked.append([sorted(r.items()) for r in requirements])
    raw = json.dumps(asked, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _clean_answer(question: Dict[str, Any], given: Any):
    """``(ok, value)``. An optional question left blank is ``""`` or ``[]``."""
    kind, required = question["type"], question["required"]
    shape, low, high = question.get("format"), question.get("min"), question.get("max")
    if shape == "multiple":
        if given in (None, ""):
            given = []
        if not isinstance(given, list):
            return False, None
        picked = [c for c in question["choices"] if c in given]
        if len(picked) != len(set(map(str, given))):
            return False, None
        if not picked:
            return not required, picked
        return (low or 0) <= len(picked) <= (high or MAX_CHOICES), picked
    if given is None:
        given = ""
    if not isinstance(given, str):
        return False, None
    text = given.replace("\r\n", "\n").strip()
    if not text:
        return not required, ""
    if kind == "choice":
        return text in question["choices"], text
    if kind == "yes_no":
        return text in YES_NO, text
    if kind == "scale":
        return text.isdecimal() and 1 <= int(text) <= (high or DEFAULT_SCALE), text
    if kind == "number":
        if len(text) > MAX_NUMBER_LENGTH or not _NUMBER.match(text):
            return False, None
        value = float(text.replace(",", "."))
        return ((low is None or value >= low) and (high is None or value <= high)), text
    if kind == "date":
        return read_moment(text, shape) is not None, text
    if kind == "link":
        return bool(len(text) <= MAX_LINK and _LINK.match(text)), text
    limit = MAX_SHORT_ANSWER if shape == "short" else MAX_LONG_ANSWER
    return (low or 0) <= len(text) <= limit, text


def read_moment(text: str, shape: Optional[str]) -> Optional[datetime]:
    """A date, a time or both, as the form sends them (``2027-01-31T18:00``)."""
    pattern, code = _DATES.get(shape or "date", _DATES["date"])
    if not pattern.match(text or ""):
        return None
    try:
        return datetime.strptime(text, code)
    except ValueError:
        return None


def clean_answers(sections: Sequence[Dict[str, Any]], answers: Any) -> Optional[List[List[Any]]]:
    """One valid answer per question (one list per step), else ``None``."""
    if not isinstance(answers, list) or len(answers) != len(sections):
        return None
    cleaned: List[List[Any]] = []
    for section, given in zip(sections, answers):
        if not isinstance(given, list) or len(given) != len(section["questions"]):
            return None
        row = []
        for question, value in zip(section["questions"], given):
            ok, clean = _clean_answer(question, value)
            if not ok:
                return None
            row.append(clean)
        cleaned.append(row)
    return cleaned


# --------------------------------------------------------------------------- #
# Positions and the whole configuration
# --------------------------------------------------------------------------- #

def normalize_position(raw: Any) -> Optional[Dict[str, Any]]:
    """One position, or ``None`` without a name. ``id`` and ``slug`` are filled
    in when missing; the slug then stays, so a link keeps working after a
    rename."""
    if not isinstance(raw, dict):
        return None
    name = _line(raw.get("name"), MAX_NAME)
    if not name:
        return None
    position_id = str(raw.get("id") or "")
    if not _POSITION_ID.match(position_id):
        position_id = new_position_id()
    places = _int(raw.get("places"))
    return {
        "id": position_id,
        "slug": slugify(raw.get("slug") or name),
        "name": name,
        "description": _text(raw.get("description"), MAX_DESCRIPTION),
        "requirements": (normalize_requirements(raw["requirements"])
                         if "requirements" in raw
                         else from_conditions(str(raw.get("id")), raw.get("conditions"))),
        "grade_id": (str(raw.get("grade_id"))
                     if _GRADE_ID.match(str(raw.get("grade_id") or "")) else None),
        "closes_at": _iso(raw.get("closes_at")),
        "auto_close": raw.get("auto_close") is True,
        "opened_at": _iso(raw.get("opened_at")),
        "places": min(places, MAX_PLACES) if places else None,
        "open": raw.get("open") is True,
        "listed": raw.get("listed") is not False,
        "forum_channel_id": _int(raw.get("forum_channel_id")),
        "ping_role_ids": _ids(raw.get("ping_role_ids"), MAX_ROLES),
        "reviewer_role_ids": _ids(raw.get("reviewer_role_ids"), MAX_ROLES),
        "accepted_role_id": _int(raw.get("accepted_role_id")),
        "sections": normalize_sections(raw.get("sections")),
    }


def normalize_panel(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    color = raw.get("color")
    if isinstance(color, bool) or not isinstance(color, int) or not 0 <= color <= 0xFFFFFF:
        color = None
    return {
        "title": _line(raw.get("title"), MAX_PANEL_TITLE),
        "description": _text(raw.get("description"), MAX_PANEL_DESCRIPTION),
        "color": color,
        "image_url": valid_image_url(raw.get("image_url")),
        "style": raw.get("style") if raw.get("style") in PANEL_STYLES else "buttons",
        "button_label": _line(raw.get("button_label"), MAX_BUTTON_LABEL),
        "placeholder": _line(raw.get("placeholder"), MAX_PLACEHOLDER),
    }


def default_config() -> Dict[str, Any]:
    return {"channel_id": None, "panel": normalize_panel({}), "positions": [],
            "admin_role_ids": [], "retention_days": DEFAULT_RETENTION_DAYS,
            "pending_days": DEFAULT_PENDING_DAYS}


def normalize_config(raw: Any) -> Dict[str, Any]:
    """The stored config, cleaned: ids and slugs unique, limits applied.
    Generic keys (``state``, ``app``) are the manager's business."""
    raw = raw if isinstance(raw, dict) else {}
    positions: List[Dict[str, Any]] = []
    stored = raw.get("positions")
    for item in stored if isinstance(stored, list) else []:
        position = normalize_position(item)
        if position is None:
            continue
        while any(p["id"] == position["id"] for p in positions):
            position["id"] = new_position_id()
        position["slug"] = unique_slug(position["slug"], (p["slug"] for p in positions))
        positions.append(position)
    retention = raw.get("retention_days")
    pending = raw.get("pending_days")
    return {
        "channel_id": _int(raw.get("channel_id")),
        "panel": normalize_panel(raw.get("panel")),
        "positions": positions[:MAX_POSITIONS],
        "admin_role_ids": _ids(raw.get("admin_role_ids"), MAX_ADMIN_ROLES),
        "retention_days": (retention if retention in RETENTION_CHOICES
                           and not isinstance(retention, bool) else DEFAULT_RETENTION_DAYS),
        "pending_days": (pending if pending in PENDING_CHOICES
                         and not isinstance(pending, bool) else DEFAULT_PENDING_DAYS),
    }


def position_by_id(config: Dict[str, Any], position_id: str) -> Optional[Dict[str, Any]]:
    return next((p for p in config.get("positions") or [] if p["id"] == position_id), None)


def position_by_slug(config: Dict[str, Any], slug: str) -> Optional[Dict[str, Any]]:
    return next((p for p in config.get("positions") or [] if p["slug"] == slug), None)


def position_problem(position: Dict[str, Any]) -> Optional[str]:
    """Why this position cannot take applications, whatever its open flag."""
    if not position.get("forum_channel_id"):
        return "forum_missing"
    if not form_sections(position):
        return "form_missing"
    return None


def takes_applications(position: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    return (bool(position.get("open")) and position_problem(position) is None
            and not expired(position, now))


# --------------------------------------------------------------------------- #
# Who may do what
# --------------------------------------------------------------------------- #

def is_admin(config: Dict[str, Any], *, manage_guild: bool, role_ids: Iterable[int]) -> bool:
    """Manage Server, or one of the module's administrator roles."""
    return bool(manage_guild or set(role_ids) & set(config.get("admin_role_ids") or []))


def reviewable_positions(config: Dict[str, Any], *, manage_guild: bool,
                         role_ids: Iterable[int]) -> List[str]:
    """The ids of the positions whose applications this member handles."""
    roles = set(role_ids)
    positions = config.get("positions") or []
    if is_admin(config, manage_guild=manage_guild, role_ids=roles):
        return [p["id"] for p in positions]
    return [p["id"] for p in positions if roles & set(p.get("reviewer_role_ids") or [])]


def can_review(config: Dict[str, Any], position_id: str, *, manage_guild: bool,
               role_ids: Iterable[int]) -> bool:
    """A deleted position's applications stay with the administrators."""
    roles = set(role_ids)
    if is_admin(config, manage_guild=manage_guild, role_ids=roles):
        return True
    position = position_by_id(config, position_id)
    return bool(position and roles & set(position.get("reviewer_role_ids") or []))
