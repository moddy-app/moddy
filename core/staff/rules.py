"""Staff team rules: config, hierarchy, who may act and what an action changes.

Pure (no Discord, no database). Who holds which post is never stored: it is read
from the Discord roles of the person. See docs/features/STAFF_TEAM.md.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

MAX_POLES = 10
MAX_LADDERS = 30
MAX_GRADES = 50
MAX_DEPTH = 8
MAX_NAME = 45
MAX_ABSENCE_DAYS = 365
DEFAULT_MAX_DAYS = 60
MAX_REASON = 500
MAX_POSITION = 20_000
MAX_COMMON_ROLES = 5          # shared by the whole team, or by one pole

ADD_POST, PROMOTE, DEMOTE, REMOVE_POST, DISMISS = (
    "add_post", "promote", "demote", "remove_post", "dismiss")
KINDS = (ADD_POST, PROMOTE, DEMOTE, REMOVE_POST, DISMISS)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def _int(value: Any) -> Optional[int]:
    try:
        return int(value) if value not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return None


def _role_list(raw: Any) -> List[int]:
    values = raw if isinstance(raw, list) else [raw]
    return list(dict.fromkeys(r for r in map(_int, values) if r))[:MAX_COMMON_ROLES]


def default_config() -> Dict[str, Any]:
    return normalize_config(None)


def normalize_config(raw: Any) -> Dict[str, Any]:
    """The stored JSON with every key present and snowflakes as ints."""
    raw = raw if isinstance(raw, dict) else {}
    poles = [{"id": str(p["id"]), "name": str(p.get("name") or "")[:MAX_NAME],
              "color": p.get("color") if isinstance(p.get("color"), int) else None,
              "role_ids": _role_list(p.get("role_ids"))}
             for p in raw.get("poles") or [] if isinstance(p, dict) and p.get("id")]
    ladders = []
    for item in raw.get("ladders") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        grades = [{"id": str(g["id"]), "role_id": _int(g.get("role_id"))}
                  for g in item.get("grades") or []
                  if isinstance(g, dict) and g.get("id") and _int(g.get("role_id"))]
        if grades:
            ladder = {"id": str(item["id"]), "pole_id": item.get("pole_id") or None,
                      "manager_grade_id": item.get("manager_grade_id") or None,
                      "grades": grades}
            # Where the card was put by hand on the dashboard (chart only).
            if all(type(item.get(axis)) is int for axis in "xy"):
                ladder |= {axis: max(-MAX_POSITION, min(MAX_POSITION, item[axis]))
                           for axis in "xy"}
            ladders.append(ladder)
    ranks = raw.get("ranks") if isinstance(raw.get("ranks"), dict) else {}
    absences = raw.get("absences") if isinstance(raw.get("absences"), dict) else {}
    max_days = absences.get("max_days", DEFAULT_MAX_DAYS)
    if not isinstance(max_days, int) or not 0 <= max_days <= MAX_ABSENCE_DAYS:
        max_days = DEFAULT_MAX_DAYS
    return {
        "poles": poles,
        "ladders": ladders,
        # ``staff_role_id``: the single role of the first version.
        "staff_role_ids": _role_list(raw.get("staff_role_ids") or raw.get("staff_role_id")),
        "ranks": {
            "enabled": ranks.get("enabled", True) is not False,
            "announce_channel_id": _int(ranks.get("announce_channel_id")),
            "log_channel_id": _int(ranks.get("log_channel_id")),
            "notify_member": ranks.get("notify_member", True) is not False,
            "reason_required": ranks.get("reason_required") is True,
        },
        "absences": {
            "enabled": absences.get("enabled") is True,
            "channel_id": _int(absences.get("channel_id")),
            "approval_required": absences.get("approval_required", True) is not False,
            "absent_role_id": _int(absences.get("absent_role_id")),
            "max_days": max_days,
            "notify_managers": absences.get("notify_managers", True) is not False,
        },
    }


# ------------------------------------------------------------------ lookups

def ladder_by_id(config, ladder_id) -> Optional[Dict[str, Any]]:
    return next((l for l in config["ladders"] if l["id"] == ladder_id), None)


def pole_by_id(config, pole_id) -> Optional[Dict[str, Any]]:
    return next((p for p in config["poles"] if p["id"] == pole_id), None)


def find_grade(config, grade_id) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], int]]:
    """``(ladder, grade, index)``; index 0 is the highest."""
    for ladder in config["ladders"]:
        for index, grade in enumerate(ladder["grades"]):
            if grade["id"] == grade_id:
                return ladder, grade, index
    return None


def grade_role_ids(config) -> Set[int]:
    return {g["role_id"] for l in config["ladders"] for g in l["grades"]}


def common_role_ids(config, ladders: Iterable[Dict[str, Any]]) -> List[int]:
    """Roles someone with a post in each of ``ladders`` has on top of their
    grades: those of the whole team, and those of every pole they are in."""
    ladders = list(ladders)
    if not ladders:
        return []
    poles = {l["pole_id"] for l in ladders}
    roles = [*config["staff_role_ids"],
             *(r for p in config["poles"] if p["id"] in poles for r in p["role_ids"])]
    return list(dict.fromkeys(roles))


@dataclass(frozen=True)
class Post:
    ladder: Dict[str, Any]
    index: int
    extra_role_ids: Tuple[int, ...] = ()   # lower grades of the same ladder, removed next time

    @property
    def grade(self) -> Dict[str, Any]:
        return self.ladder["grades"][self.index]


def posts_of(config, role_ids: Iterable[int]) -> List[Post]:
    """One post per ladder the person holds a grade of: the highest one counts."""
    held = set(role_ids)
    posts = []
    for ladder in config["ladders"]:
        found = [i for i, g in enumerate(ladder["grades"]) if g["role_id"] in held]
        if found:
            posts.append(Post(ladder, found[0], tuple(
                ladder["grades"][i]["role_id"] for i in found[1:])))
    return posts


def ancestor_grades(config, ladder) -> Set[str]:
    """Grades that manage ``ladder``: its manager grade, the grades above it in
    that ladder, then recursively the managers of that ladder."""
    result: Set[str] = set()
    seen = {ladder["id"]}
    current = ladder
    while current and current.get("manager_grade_id"):
        found = find_grade(config, current["manager_grade_id"])
        if found is None:
            break
        parent, _, index = found
        if parent["id"] in seen:
            break
        result.update(g["id"] for g in parent["grades"][:index + 1])
        seen.add(parent["id"])
        current = parent
    return result


def manages_ladder(config, role_ids: Iterable[int], ladder) -> bool:
    held = {p_grade["id"] for l in config["ladders"] for p_grade in l["grades"]
            if p_grade["role_id"] in set(role_ids)}
    return bool(held & ancestor_grades(config, ladder))


def manageable_grade_ids(config, role_ids: Iterable[int]) -> List[str]:
    role_ids = set(role_ids)
    return [g["id"] for l in config["ladders"] if manages_ladder(config, role_ids, l)
            for g in l["grades"]]


# ------------------------------------------------------------------ editing (/config)

def grades_under(config, grade_ids: Iterable[str]) -> Set[str]:
    """Every grade managed by one of ``grade_ids``, directly or not."""
    result: Set[str] = set()
    todo = set(grade_ids)
    while todo:
        below = {g["id"] for l in config["ladders"] if l["manager_grade_id"] in todo
                 for g in l["grades"]}
        todo = below - result
        result |= below
    return result


def _drop_empty(config) -> None:
    config["ladders"] = [l for l in config["ladders"] if l["grades"]]


def add_grades(config, role_ids: Iterable[int]) -> List[str]:
    """One new ladder with these roles, highest first; the ids of its grades."""
    used = grade_role_ids(config)
    grades = [{"id": new_id("g"), "role_id": r} for r in dict.fromkeys(role_ids) if r not in used]
    if grades:
        config["ladders"].append({"id": new_id("l"), "pole_id": None, "manager_grade_id": None,
                                  "grades": grades})
    return [g["id"] for g in grades]


def next_options(config, grade_id: str) -> List[str]:
    """Grades that can come right above ``grade_id`` without making a loop."""
    ladder, _, index = find_grade(config, grade_id)
    own = [g["id"] for g in ladder["grades"]]
    under = grades_under(config, own if index == 0 else [grade_id])
    return [g["id"] for l in config["ladders"] for g in l["grades"]
            if g["id"] != grade_id and g["id"] not in under]


def set_next(config, grade_id: str, next_id: Optional[str]) -> None:
    """``next_id`` becomes the promotion after ``grade_id`` (None: there is none).

    The top grade of a ladder brings the whole ladder along; any other grade
    moves alone.
    """
    ladder, grade, index = find_grade(config, grade_id)
    if next_id is None:
        if index:
            del ladder["grades"][index]
            config["ladders"].insert(config["ladders"].index(ladder) + 1, {
                "id": new_id("l"), "pole_id": ladder["pole_id"],
                "manager_grade_id": ladder["manager_grade_id"], "grades": [grade]})
        return
    if next_id not in next_options(config, grade_id):
        return
    host = find_grade(config, next_id)[0]
    moved = ladder["grades"][:] if index == 0 and host is not ladder else [grade]
    ladder["grades"] = [g for g in ladder["grades"] if g not in moved]
    at = find_grade(config, next_id)[2] + 1
    host["grades"][at:at] = moved
    _drop_empty(config)
    under = grades_under(config, [g["id"] for g in moved])
    for other in config["ladders"]:
        if (host["pole_id"] and other["grades"][0]["id"] in under
                and other["pole_id"] in (None, ladder["pole_id"])):
            other["pole_id"] = host["pole_id"]


def set_manager(config, ladder, grade_id: Optional[str]) -> None:
    """The ladder joins the pole of the grade that manages it, when it has one."""
    ladder["manager_grade_id"] = grade_id
    found = find_grade(config, grade_id)
    if found and found[0]["pole_id"]:
        set_pole(config, ladder, found[0]["pole_id"])


def manager_options(config, ladder) -> List[str]:
    """Grades of the other ladders that can manage ``ladder`` without a loop."""
    own = {g["id"] for g in ladder["grades"]}
    under = grades_under(config, own)
    return [g["id"] for l in config["ladders"] for g in l["grades"]
            if g["id"] not in own and g["id"] not in under]


def set_pole(config, ladder, pole_id: Optional[str]) -> None:
    """The ladder changes pole, with what it manages in the same pole or in none:
    a branch that has its own pole keeps it."""
    before = (None, ladder["pole_id"])
    under = grades_under(config, [g["id"] for g in ladder["grades"]])
    for other in config["ladders"]:
        if other is ladder or (other["grades"][0]["id"] in under and other["pole_id"] in before):
            other["pole_id"] = pole_id


def join_pole(config, ladder, pole_id: Optional[str], position) -> None:
    """``set_pole``, but a grade on its own takes its place among the grades of
    the pole, in the order of the Discord roles (``position(role_id)``)."""
    alone = (len(ladder["grades"]) == 1 and not ladder["manager_grade_id"]
             and not any(l["manager_grade_id"] == ladder["grades"][0]["id"]
                         for l in config["ladders"]))
    others = [(position(g["role_id"]), l, g) for l in config["ladders"]
              if l is not ladder and pole_id and l["pole_id"] == pole_id for g in l["grades"]]
    if not alone or not others:
        set_pole(config, ladder, pole_id)
        return
    grade = ladder["grades"][0]
    height = position(grade["role_id"])
    lower = [o for o in others if o[0] < height]
    _, host, near = (max(lower, key=lambda o: o[0]) if lower
                     else min(others, key=lambda o: o[0]))
    config["ladders"].remove(ladder)
    host["grades"].insert(host["grades"].index(near) + (0 if lower else 1), grade)


def remove_grade(config, grade_id: str) -> None:
    """What the grade managed goes to its neighbour, else to its own manager."""
    ladder, _, index = find_grade(config, grade_id)
    del ladder["grades"][index]
    rest = ladder["grades"]
    heir = rest[max(index - 1, 0)]["id"] if rest else ladder["manager_grade_id"]
    for other in config["ladders"]:
        if other["manager_grade_id"] == grade_id:
            other["manager_grade_id"] = heir
    _drop_empty(config)


# ------------------------------------------------------------------ config problems

def config_problem(config) -> Optional[str]:
    """First structural problem of a normalized config (422 code), or None."""
    pole_ids = {p["id"] for p in config["poles"]}
    roles: Set[int] = set()
    for ladder in config["ladders"]:
        if ladder["pole_id"] and ladder["pole_id"] not in pole_ids:
            return "staff_unknown_pole"
        if ladder["manager_grade_id"] and not find_grade(config, ladder["manager_grade_id"]):
            return "staff_unknown_manager"
        for grade in ladder["grades"]:
            if grade["role_id"] in roles:
                return "staff_duplicate_role"
            roles.add(grade["role_id"])
    # Two poles may share a role; nothing else can be used twice.
    shared = {r for p in config["poles"] for r in p["role_ids"]}
    for group in (config["staff_role_ids"], shared,
                  [r for r in (config["absences"]["absent_role_id"],) if r]):
        if roles & set(group):
            return "staff_duplicate_role"
        roles |= set(group)
    for ladder in config["ladders"]:
        seen = {ladder["id"]}
        current = ladder
        while current["manager_grade_id"]:
            current = find_grade(config, current["manager_grade_id"])[0]
            if current["id"] in seen:
                return "staff_cycle"
            seen.add(current["id"])
        if len(seen) > MAX_DEPTH:
            return "staff_too_deep"
    absences = config["absences"]
    if absences["enabled"] and absences["approval_required"] and not absences["channel_id"]:
        return "staff_channel_required"
    return None


def managed_roles_of_config(config) -> Set[int]:
    """Every role the config makes Moddy hand out."""
    roles = grade_role_ids(config)
    roles |= {*config["staff_role_ids"], *(r for p in config["poles"] for r in p["role_ids"])}
    return roles | {r for r in (config["absences"]["absent_role_id"],) if r}


def added_role_ids(previous, new) -> Set[int]:
    """Roles newly handed out (or moved to another grade) by ``new``."""
    before = {(g["id"], g["role_id"]) for l in previous["ladders"] for g in l["grades"]}
    added = {g["role_id"] for l in new["ladders"] for g in l["grades"]
             if (g["id"], g["role_id"]) not in before}
    added |= set(new["staff_role_ids"]) - set(previous["staff_role_ids"])
    poles = {p["id"]: p["role_ids"] for p in previous["poles"]}
    for pole in new["poles"]:
        added |= set(pole["role_ids"]) - set(poles.get(pole["id"], ()))
    absent = new["absences"]["absent_role_id"]
    if absent and absent != previous["absences"]["absent_role_id"]:
        added.add(absent)
    return added


def reshaped_role_ids(previous, new) -> Set[int]:
    """Roles of every new or modified ladder (grades, their order or role, its
    manager) and of the ladders below them (SPEC §8, same rule as the backend).
    Joining a pole counts for the common roles it brings. Names, colours and the
    display order are free."""
    def shape(ladder):
        return (tuple((g["id"], g["role_id"]) for g in ladder["grades"]),
                ladder["manager_grade_id"])

    before = {l["id"]: shape(l) for l in previous["ladders"]}
    changed = {l["id"] for l in new["ladders"] if before.get(l["id"]) != shape(l)}
    owner = {g["id"]: l["id"] for l in new["ladders"] for g in l["grades"]}
    while True:
        below = {l["id"] for l in new["ladders"] if owner.get(l["manager_grade_id"]) in changed}
        if below <= changed:
            break
        changed |= below
    brought = {l["id"]: set(common_role_ids(previous, [l])) for l in previous["ladders"]}
    joined = {r for l in new["ladders"]
              for r in set(common_role_ids(new, [l])) - brought.get(l["id"], set())}
    return joined | {g["role_id"] for l in new["ladders"] if l["id"] in changed
                     for g in l["grades"]}


# ------------------------------------------------------------------ actions

@dataclass
class Plan:
    """What an action changes. ``code`` set = refused, nothing else is."""

    code: Optional[str] = None
    kind: str = ""                       # event kind written to staff_events
    add: List[int] = field(default_factory=list)
    remove: List[int] = field(default_factory=list)
    ladder: Optional[Dict[str, Any]] = None
    from_grade: Optional[Dict[str, Any]] = None
    to_grade: Optional[Dict[str, Any]] = None
    #: Part of ``add`` shared by the team or a pole: a deleted one is skipped.
    common: List[int] = field(default_factory=list)
    #: Ladders whose rank the actor must manage.
    ladders: List[Dict[str, Any]] = field(default_factory=list)


def _refused(code: str) -> Plan:
    return Plan(code=code)


def plan(config, role_ids: Iterable[int], kind: str, *, ladder_id: Optional[str] = None,
         grade_id: Optional[str] = None) -> Plan:
    """The role changes of ``kind`` for someone holding ``role_ids``."""
    role_ids = set(role_ids)
    posts = posts_of(config, role_ids)

    def common(ladders) -> Tuple[List[int], List[int]]:
        """Common roles to give and to take back once the posts are ``ladders``."""
        after = common_role_ids(config, ladders)
        before = common_role_ids(config, [p.ladder for p in posts])
        return ([r for r in after if r not in role_ids],
                [r for r in before if r in role_ids and r not in after])

    if kind == DISMISS:
        if not posts:
            return _refused("not_in_team")
        remove = [r for p in posts for r in (p.grade["role_id"], *p.extra_role_ids)]
        return Plan(kind="dismissed", remove=remove + common([])[1], ladders=[p.ladder for p in posts])

    target = find_grade(config, grade_id) if grade_id else None
    if grade_id and target is None:
        return _refused("grade_not_found")
    ladder = target[0] if target else ladder_by_id(config, ladder_id)
    if ladder is None or (ladder_id and ladder["id"] != ladder_id):
        return _refused("grade_not_found")
    post = next((p for p in posts if p.ladder["id"] == ladder["id"]), None)

    if kind == ADD_POST:
        if post:
            return _refused("already_has_post")
        index = target[2] if target else len(ladder["grades"]) - 1
        grade = ladder["grades"][index]
        shared, _ = common([ladder, *(p.ladder for p in posts)])
        return Plan(kind="post_added" if posts else "hired", add=[grade["role_id"], *shared],
                    common=shared, ladder=ladder, to_grade=grade, ladders=[ladder])

    if post is None:
        return _refused("not_in_team")
    current = [post.grade["role_id"], *post.extra_role_ids]

    if kind == REMOVE_POST:
        _, shared = common([p.ladder for p in posts if p is not post])
        return Plan(kind="post_removed", remove=current + shared, ladder=ladder,
                    from_grade=post.grade, ladders=[ladder])

    if kind not in (PROMOTE, DEMOTE):
        return _refused("wrong_direction")
    up = kind == PROMOTE
    if target:
        index = target[2]
        if index == post.index or (index < post.index) != up:
            return _refused("wrong_direction")
    else:
        index = post.index - 1 if up else post.index + 1
        if not 0 <= index < len(ladder["grades"]):
            return _refused("no_higher" if up else "no_lower")
    grade = ladder["grades"][index]
    shared, _ = common([p.ladder for p in posts])
    return Plan(kind="promoted" if up else "demoted", add=[grade["role_id"], *shared],
                common=shared,
                remove=[r for r in current if r != grade["role_id"]], ladder=ladder,
                from_grade=post.grade, to_grade=grade, ladders=[ladder])


def deduce(config, role_ids: Iterable[int], role_id: int
           ) -> Optional[Tuple[str, str, Optional[str]]]:
    """What picking ``role_id`` means for someone holding ``role_ids``:
    ``(kind, ladder_id, grade_id)``. A rank of a new ladder is a new post, a higher
    or lower one a promotion or a demotion, the one held now its removal. ``None``
    when the role is no rank."""
    for ladder in config["ladders"]:
        for index, grade in enumerate(ladder["grades"]):
            if grade["role_id"] != role_id:
                continue
            post = next((p for p in posts_of(config, role_ids)
                         if p.ladder["id"] == ladder["id"]), None)
            if post is None:
                return ADD_POST, ladder["id"], grade["id"]
            if index == post.index:
                return REMOVE_POST, ladder["id"], None
            return (PROMOTE if index < post.index else DEMOTE), ladder["id"], grade["id"]
    return None


# ------------------------------------------------------------------ absences

def parse_day(text: str) -> Optional[date]:
    text = (text or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def absence_period(start: str, end: str, *, max_days: int,
                   now: datetime) -> Tuple[Optional[str], Optional[datetime], Optional[datetime]]:
    """``(code, starts_at, ends_at)``. Both days are included; an empty start is today."""
    first = parse_day(start) if (start or "").strip() else now.date()
    last = parse_day(end)
    if first is None or last is None or last < first or last < now.date():
        return "absence_invalid_dates", None, None
    days = (last - first).days + 1
    if days > MAX_ABSENCE_DAYS or (max_days and days > max_days):
        return "absence_too_long", None, None
    starts = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
    return None, max(starts, now) if first <= now.date() else starts, \
        datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=1)
