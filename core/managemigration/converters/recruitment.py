"""Manage's recruitment -> the ``recruitment`` module (MDY-158).

The stored shape is written as plain data (core/recruitment/rules.py and
requirements.py hold the limits). A Manage
panel button becomes a position, its form becomes the position's steps, and the
applications become rows of ``recruitment_applications``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional

from core.managemigration.base import (Conversion, Converter, GuildView, ModuleReport, moment,
                                       snowflake, snowflakes, text, usable_channel, usable_role)

MODULE_ID = "recruitment"

MAX_POSITIONS, MAX_SECTIONS, MAX_QUESTIONS, MAX_CHOICES, MAX_ROLES = 10, 10, 10, 10, 5
NAME, SLUG, DESCRIPTION, SECTION_TITLE, SECTION_DESC, QUESTION, CHOICE = 45, 40, 200, 45, 200, 100, 80
HELP, SCALE_LABEL = 200, 40
#: Characters an answer may be asked for, per format.
MAX_MIN_LENGTH = {"short": 200, "long": 500}
SCALE_MIN, SCALE_MAX, COOLDOWN_MAX = 3, 10, 365
#: Manage type -> Moddy type and format.
_TYPES = {"short_text": ("text", "short"), "long_text": ("text", "long"),
          "multiple_choice": ("choice", "single"), "dropdown": ("choice", "single"),
          "checkbox": ("choice", "multiple"), "linear_scale": ("scale", None),
          "date": ("date", "date"), "time": ("date", "time")}
_STATUS = {"pending": "pending", "reviewing": "pending", "accepted": "accepted",
           "refused": "refused"}


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def position_id(button_id: Any) -> str:
    """Stable: a second run finds the same position."""
    return "p_" + hashlib.sha1(str(button_id).encode()).hexdigest()[:8]


def _slug(name: str) -> str:
    plain = unicodedata.normalize("NFD", name.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:SLUG] or "position"


def _whole(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _blank(label: str, kind: str = "text", shape: Optional[str] = "long",
           required: bool = False) -> Dict[str, Any]:
    """A question with every key the stored form has."""
    return {"label": label, "type": kind, "format": shape, "help": "", "required": required,
            "choices": [], "min": None, "max": None, "low": "", "high": ""}


def _question(raw: Mapping[str, Any], report: ModuleReport) -> Optional[Dict[str, Any]]:
    kind = str(raw.get("type") or "short_text")
    label = text(raw.get("label"), QUESTION) or "?"
    if kind == "file_upload":
        report.miss("recruitment_file_question", question=label)
        return None
    out = _blank(label, *_TYPES.get(kind, ("text", "short")), raw.get("required") is True)
    out["help"] = text(raw.get("description"), HELP)
    if kind == "linear_scale":
        _scale(out, raw)
    elif out["type"] == "choice":
        options = [o.get("label") if isinstance(o, Mapping) else o for o in _list(raw.get("options"))]
        choices = list(dict.fromkeys(
            text(str(o), CHOICE) for o in options if str(o or "").strip()))
        if len(choices) > MAX_CHOICES:
            report.miss("recruitment_choices_limited", question=label)
        out["choices"] = choices[:MAX_CHOICES]
        if len(choices) < 2:
            out.update(type="text", format="long", choices=[])
    if not _validation(out, _map(raw.get("validation"))) or raw.get("conditional") \
            or raw.get("charLimit"):
        report.miss("recruitment_question_options")
    return out


def _scale(out: Dict[str, Any], raw: Mapping[str, Any]) -> None:
    """Moddy's scales start at 1 and have 3 to 10 steps. Another range becomes a
    list of numbers, or a number between two bounds."""
    low, high = _whole(raw.get("scaleMin"), 1), _whole(raw.get("scaleMax"), 5)
    if low == 1 and SCALE_MIN <= high <= SCALE_MAX:
        out.update(max=high, low=text(raw.get("labelMin"), SCALE_LABEL),
                   high=text(raw.get("labelMax"), SCALE_LABEL))
        return
    if 2 <= high - low + 1 <= MAX_CHOICES:
        out.update(type="choice", format="single",
                   choices=[str(n) for n in range(low, high + 1)])
    else:
        out.update(type="number", format=None, min=low, max=high if high >= low else None)
    ends = [str(raw.get(key) or "").strip() for key in ("labelMin", "labelMax")]
    if any(ends) and not out["help"]:
        out["help"] = text(f"{low} = {ends[0] or '-'}, {high} = {ends[1] or '-'}", HELP)


def _validation(out: Dict[str, Any], rule: Mapping[str, Any]) -> bool:
    """Carry the rule of a text question over; False when Moddy has none like it."""
    kind = rule.get("type")
    if not kind or kind == "none":
        return True
    if out["type"] != "text":
        return False
    if kind == "url":
        out.update(type="link", format=None)
    elif kind == "number":
        out.update(type="number", format=None)
    elif kind == "min_length":
        wanted = _whole(rule.get("value"))
        if wanted > MAX_MIN_LENGTH[out["format"]]:
            out["format"] = "long"
        kept = min(wanted, MAX_MIN_LENGTH[out["format"]])
        out["min"] = kept if kept > 0 else None
        return kept == wanted
    else:
        return False
    return True


def convert_form(data: Mapping[str, Any], report: ModuleReport) -> List[Dict[str, Any]]:
    """The form's questions cut into steps. Each question keeps its Manage id
    under ``id`` (dropped by Moddy's normalisation) to place old answers."""
    sections: List[Dict[str, Any]] = []
    # Moddy drops a step without a title.
    first = text(data.get("title"), SECTION_TITLE) or "Questions"
    current = {"title": first, "description": "", "questions": []}
    for raw in _list(data.get("questions")):
        raw = _map(raw)
        if raw.get("type") == "section":
            if current["questions"]:
                sections.append(current)
            current = {"title": text(raw.get("label"), SECTION_TITLE) or first,
                       "description": text(raw.get("description"), SECTION_DESC), "questions": []}
            continue
        question = _question(raw, report)
        if question is None:
            continue
        if len(current["questions"]) == MAX_QUESTIONS:
            sections.append(current)
            current = {"title": current["title"], "description": "", "questions": []}
        question["id"] = str(raw.get("id"))
        current["questions"].append(question)
    if current["questions"]:
        sections.append(current)
    if len(sections) > MAX_SECTIONS:
        report.miss("recruitment_questions_limited",
                    count=sum(len(s["questions"]) for s in sections[MAX_SECTIONS:]))
    return sections[:MAX_SECTIONS]


def _answer(question: Mapping[str, Any], value: Any) -> Any:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, Mapping):
        return str(value.get("originalName") or "")
    answer = "" if value is None else str(value)
    return ([answer] if answer else []) if question["format"] == "multiple" else answer


def snapshot(position: Mapping[str, Any], sections: List[Dict[str, Any]],
             application: Mapping[str, Any]) -> Dict[str, Any]:
    """What ``recruitment_applications.form`` holds."""
    answers = _map(application.get("answers"))
    out = []
    known = set()
    for section in sections:
        questions = [{k: v for k, v in q.items() if k != "id"} for q in section["questions"]]
        known.update(q["id"] for q in section["questions"])
        out.append({**section, "questions": questions,
                    "answers": [_answer(q, answers.get(q["id"])) for q in section["questions"]]})
    # Answers to questions edited away since: kept as they were.
    extra = [(k, v) for k, v in answers.items() if k not in known]
    for start in range(0, len(extra), MAX_QUESTIONS):
        chunk = extra[start:start + MAX_QUESTIONS]
        questions = [_blank(str(k)[:QUESTION]) for k, _ in chunk]
        out.append({"title": "Questions", "description": "", "questions": questions,
                    "answers": [_answer(q, v) for q, (_, v) in zip(questions, chunk)]})
    return {
        "position": {"id": position["id"], "slug": position["slug"], "name": position["name"]},
        "sections": out,
        "member": {"name": str(application.get("username") or application.get("userId")),
                   "badge": "", "avatar_url": None},
        "manage": {key: application.get(key) for key in ("id", "votes", "notes", "history")},
    }


def convert(data: Mapping[str, Any], view: GuildView, report: ModuleReport) -> Conversion:
    data = _map(data)
    cfg = _map(data.get("config"))
    forms = {str(f.get("key")): _map(f.get("data")) for f in _list(data.get("forms"))
             if isinstance(f, Mapping)}
    permissions = _map(cfg.get("permissions"))

    def roles(*sources: Any, assign: bool = False) -> List[int]:
        kept: List[int] = []
        for raw in (r for source in sources for r in snowflakes(source)):
            if raw == view.guild_id:
                continue
            if raw not in view.roles:
                # Manage's lists mix roles and members.
                report.miss("recruitment_member_rights", id=str(raw))
                continue
            if raw not in kept:
                kept.append(raw)
        if len(kept) > MAX_ROLES:
            report.miss("recruitment_roles_limited")
        return kept[:MAX_ROLES]

    reviewers = roles(permissions.get("review"), cfg.get("staffRoles"))
    admins = roles(permissions.get("admin"), permissions.get("manageForms"))

    positions: List[Dict[str, Any]] = []
    sections_by_position: Dict[str, List[Dict[str, Any]]] = {}
    slugs: List[str] = []

    cooldown = max(_whole(cfg.get("cooldownDays")), 0)
    if cooldown > COOLDOWN_MAX:
        report.miss("recruitment_cooldown", days=COOLDOWN_MAX)

    def _cooldown(pid: str) -> List[Dict[str, Any]]:
        """The wait before applying again, a condition of each position."""
        if not cooldown:
            return []
        rid = "r_" + hashlib.sha1(f"{pid}:cooldown".encode()).hexdigest()[:8]
        return [{"id": rid, "type": "cooldown", "strict": True,
                 "days": min(cooldown, COOLDOWN_MAX)}]

    def build(button_id: str, form_key: str, button: Mapping[str, Any]) -> Dict[str, Any]:
        form = forms.get(form_key, {})
        name = text(button.get("label") or form.get("title") or form_key, NAME) or "?"
        base = slug = _slug(name)
        number = 1
        while slug in slugs:
            number += 1
            slug = f"{base[:SLUG - 4]}-{number}"
        slugs.append(slug)
        sections = convert_form(form, report)
        pid = position_id(button_id)
        sections_by_position[pid] = sections
        forum = None
        destination = button.get("destinationType") or "channel"
        if destination == "forum":
            forum = usable_channel(view, button.get("logsChannelId") or button.get("channelId"),
                                   report, "forum")
        opened = button.get("active", True) is not False
        if opened and (forum is None or not sections):
            report.miss("recruitment_position_closed", position=name)
            opened = False
        if any(button.get(k) for k in ("threadRoles", "threadUsers", "decisionButtons")):
            report.miss("recruitment_button_options")
        ping = usable_role(view, button.get("pingRoleId"), report)
        return {
            "id": pid, "slug": slug, "name": name,
            "description": text(form.get("description"), DESCRIPTION),
            "requirements": _cooldown(pid), "places": None, "open": opened, "listed": True,
            "forum_channel_id": forum, "ping_role_ids": [ping] if ping else [],
            "reviewer_role_ids": reviewers,
            "accepted_role_id": usable_role(view, button.get("acceptRoleId"), report, assign=True),
            "sections": sections,
        }

    buttons = [_map(b) for b in _list(cfg.get("buttons"))]
    if len(buttons) > MAX_POSITIONS:
        report.miss("recruitment_positions_limited", count=len(buttons) - MAX_POSITIONS)
    for button in buttons[:MAX_POSITIONS]:
        positions.append(build(str(button.get("id")), str(button.get("formKey")), button))

    panel = _map(cfg.get("panel"))
    color = panel.get("color")
    if isinstance(color, str):
        try:
            color = int(color.lstrip("#"), 16)
        except ValueError:
            color = None
    if cfg.get("templates"):
        report.miss("recruitment_templates")
    if cfg.get("logsChannelId") or any(b.get("logsChannelId") and b.get("destinationType") != "forum"
                                       for b in buttons):
        report.miss("recruitment_logs_channel")
    if any(form.get("bannerUrl") or form.get("themeIndex") for form in forms.values()):
        report.miss("recruitment_form_style")

    config = {
        "channel_id": usable_channel(view, panel.get("channelId"), report, "text", "news"),
        "panel": {"title": text(panel.get("title"), 100), "description": text(panel.get("desc"), 800),
                  "color": color if isinstance(color, int) else None, "image_url": None,
                  "style": "buttons", "button_label": "", "placeholder": ""},
        "positions": [{**p, "sections": [
            {**s, "questions": [{k: v for k, v in q.items() if k != "id"} for q in s["questions"]]}
            for s in p["sections"]]} for p in positions],
        "admin_role_ids": admins,
        # Manage keeps every application: nothing imported may be purged, nor
        # closed as expired (its candidate would get a DM).
        "retention_days": 0,
        "pending_days": 0,
    }

    rows = []
    known = {p["id"]: p for p in positions}
    notes = False
    for application in _list(data.get("applications")):
        application = _map(application)
        user = snowflake(application.get("userId"))
        status = _STATUS.get(str(application.get("status")))
        if user is None or status is None:
            report.miss("recruitment_application_skipped")
            continue
        pid = position_id(application.get("buttonId"))
        position = known.get(pid)
        if position is None:
            # Its button is gone: keep the application under its form's name.
            form_key = str(application.get("formKey"))
            name = text(forms.get(form_key, {}).get("title") or form_key, NAME) or "?"
            position = {"id": pid, "slug": _slug(name), "name": name}
            sections_by_position.setdefault(pid, convert_form(forms.get(form_key, {}), report))
        notes = notes or bool(application.get("notes") or application.get("votes"))
        submitted = moment(application.get("submittedAt"))
        decided = moment(application.get("closedAt")) if status != "pending" else None
        rows.append({
            "manage_id": str(application.get("id")), "user_id": user, "position_id": pid,
            "status": status, "form": snapshot(position, sections_by_position[pid], application),
            "submitted_at": submitted, "decided_at": decided,
            "decided_by": snowflake(application.get("decidedBy")) if status != "pending" else None,
        })
    if notes:
        report.miss("recruitment_votes_notes")
    report.count("recruitment_positions", len(positions))
    report.count("recruitment_applications", len(rows))
    if not positions:
        report.miss("recruitment_no_position")
    # Without a position the module cannot start: kept, but paused (not a failure).
    return Conversion(report, config=config, rows={"applications": rows},
                      paused=cfg.get("enabled") is not True or not positions)


CONVERTERS = (Converter("recruitment", MODULE_ID, convert),)
