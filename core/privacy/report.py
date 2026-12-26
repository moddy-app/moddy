"""The page a person opens to read their data (``moddy-data.html`` in the ZIP).

``data.json`` is for machines; this is the same data for a human: sorted by theme,
in their language, with the name of the servers. One file, no script, nothing
loaded from outside. Everything stored is escaped: part of it was written by others.

Pure: the words come in ``words`` (the ``privacy.report`` section of a locale) and
the server names in ``servers``. See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from core.privacy.export import jsonable

#: Theme -> its lists, in reading order. A list in none of them goes in "other".
SECTIONS: Dict[str, Tuple[str, ...]] = {
    "account": ("account", "subscription_servers", "staff_permissions", "account_changes",
                "dashboard_sessions", "linked_roles"),
    "saved": ("reminders", "saved_messages"),
    "brocoli": ("ai_conversations", "ai_messages", "ai_actions"),
    "activity": ("levels", "balances", "economy_servers", "purchases", "arrivals_by_invitation",
                 "invitations_sent", "one_time_rewards", "bumps"),
    "messages": ("notifications", "notification_deliveries", "notification_reports",
                 "interserver_messages"),
    "support": ("support_requests", "support_messages", "form_submissions", "form_answers",
                "tickets", "ticket_messages", "ticket_ratings_given", "ticket_ratings_received"),
    "lineup": ("lineup_profile", "lineup_experiences", "lineup_posts", "lineup_badges",
               "lineup_reports_sent", "lineup_servers_claimed", "lineup_bots_claimed"),
    "moderation": ("cases", "case_sanctions", "case_comments", "case_appeals",
                   "global_sanction_deadlines", "automod_pending_decisions",
                   "automod_profile_checks", "automod_reviewed_content",
                   "automod_quality_corpus", "leaked_token_alerts"),
    "altguard": ("altguard_identity", "memberships", "consent_log", "observations",
                 "altguard_status", "altguard_verifications", "altguard_invitations"),
    "servers": ("saved_roles", "member_applications", "server_installations", "server_backups"),
    "technical": ("actions", "errors", "external_api_calls", "usage_events"),
}

#: List -> (its details, the column naming the parent). The parent is known by ``id``
#: (``submission_id`` for a form), which stays out of the page.
CHILDREN: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "ai_conversations": (("ai_messages", "conversation_id"), ("ai_actions", "conversation_id")),
    "support_requests": (("support_messages", "request_id"),),
    "form_submissions": (("form_answers", "submission_id"),),
    "cases": (("case_sanctions", "case_id"), ("case_comments", "case_id"),
              ("case_appeals", "case_id")),
}

#: Only of use to a machine: in data.json, not on the page (it says so).
HIDDEN = frozenset({
    "id", "user_id", "discord_user_id", "message_id", "channel_id", "case_id", "request_id",
    "submission_id", "form_id", "notification_id", "conversation_id", "seq", "ck", "moddy_id",
    "original_channel_id", "original_message_id", "author_id", "stripe_customer_id", "avatar",
    "banner", "accent_color", "icon", "bot_id", "role_id", "variables", "platforms", "embeds",
    "target_id", "discord_snapshot", "added_source", "pushed_at", "utm", "exists", "platform",
    "mfa_enabled", "premium_type",
})
SERVER_FIELDS = frozenset({"guild_id", "server_id", "source_guild_id", "original_guild_id",
                           "scope_id"})
#: Their values are a short list of codes, translated in ``words["values"]``.
CODE_FIELDS = frozenset({"status", "kind", "type", "action", "new_action", "level", "source",
                         "verdict", "verdict_humain", "state", "route", "issuer_type",
                         "author_type", "author", "role", "scope_type", "verification_status",
                         "subscription_interval", "target_type", "reason"})
#: Shown as a text of its own rather than as one more line.
TEXT_FIELDS = ("title", "message", "subject", "content", "contenu", "body", "comment", "bio",
               "description")
CHATS = frozenset({"ai_messages", "support_messages", "ticket_messages"})
#: Rows drawn per list; the rest is counted, and in data.json.
ROW_LIMIT = 500
OPEN_ROWS = 10

_DATE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)\S*)?$")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

_CSS = """
:root{--bg:#f4f5f7;--card:#fff;--text:#17181c;--soft:#5d6470;--line:#e3e5e9;--accent:#1f3bff;
--tint:#eef1ff;color-scheme:light dark}
@media(prefers-color-scheme:dark){:root{--bg:#111214;--card:#1c1d21;--text:#f0f1f3;--soft:#a3a9b5;
--line:#303238;--accent:#8fa0ff;--tint:#23283f}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:860px;margin:0 auto;padding:40px 20px 80px}
h1{font-size:30px;line-height:1.2;margin:0 0 8px}
h2{font-size:22px;margin:48px 0 12px}
p{margin:0 0 8px}a{color:var(--accent)}
.soft{color:var(--soft);font-size:14px}
.notice,.row,.fold{background:var(--card);border:1px solid var(--line);border-radius:12px}
.notice{padding:16px 20px;margin:20px 0}.notice ul{margin:4px 0 0;padding-left:20px}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:24px 0}
nav a{background:var(--tint);color:var(--accent);border-radius:99px;padding:6px 14px;
text-decoration:none;font-size:15px}
.fold{margin:0 0 12px;overflow:hidden}
summary{cursor:pointer;padding:14px 20px;font-weight:600}
summary span{color:var(--soft);font-weight:400}
.rows{padding:0 20px 16px}
.row{padding:14px 16px;margin:0 0 10px;overflow-wrap:anywhere}
dl{display:grid;grid-template-columns:minmax(110px,200px) 1fr;gap:4px 16px;margin:0}
dt{color:var(--soft)}dd{margin:0;overflow-wrap:anywhere}
.text{white-space:pre-wrap;margin:0 0 10px}.text:last-child{margin:0}
.text.title{font-weight:600;margin-bottom:4px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:15px}
th{color:var(--soft);font-weight:400;text-align:left}
th,td{padding:8px 16px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
.rows>.row:only-child{border:0;padding:0;margin:0}
.sub{margin:14px 0 6px;font-weight:600;font-size:15px}
.say{background:var(--tint);border-radius:12px;padding:8px 14px;margin:0 0 8px;max-width:88%;
overflow-wrap:anywhere;width:fit-content}
.say.me{margin-left:auto}.say .soft{font-size:13px}
@media(max-width:560px){th,td{min-width:112px}dl{grid-template-columns:1fr;gap:0}dd{margin:0 0 8px}}
@media print{body{background:#fff}.fold,.row{break-inside:avoid-page}}
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def pretty(key: str) -> str:
    """A name nobody translated (a setting, a nested key): still readable."""
    return key.replace("_", " ").replace(".", " ").strip().capitalize()


def _rich(text: str) -> str:
    """Discord's bold, titles and code, on escaped text; emoji codes are dropped."""
    text = re.sub(r"<a?:\w+:\d+>\s?", "", text).strip()
    text = re.sub(r"^(?:#{1,3}|-#) ", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", _esc(text))
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)


def _linked(text: str) -> str:
    return re.sub(r"(https://[\w./-]+)", r'<a href="\1" rel="noopener noreferrer">\1</a>',
                  _esc(text))


def _spoken(content: Any) -> str:
    """The words of a chat message: a text, or the text blocks of an AI message."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _spoken(content.get("text") or content.get("content") or "")
    if isinstance(content, list):
        return "\n".join(filter(None, (_spoken(block) for block in content)))
    return ""


class _Page:
    def __init__(self, words: Mapping[str, Any], servers: Mapping[str, str]):
        self.words, self.servers = words, servers

    # -- words ------------------------------------------------------------- #

    def label(self, key: str) -> str:
        return self.words["fields"].get(key) or pretty(key)

    def list_name(self, key: str) -> str:
        return self.words["lists"].get(key) or pretty(key)

    def date(self, value: str) -> Optional[str]:
        match = _DATE.match(value)
        if match is None:
            return None
        year, month, day, hour, minute = match.groups()
        months = self.words["months"].split()
        if not 1 <= int(month) <= len(months):
            return None
        out = f"{int(day)} {months[int(month) - 1]} {year}"
        return f"{out}, {hour}:{minute}" if hour else out

    def server(self, value: Any) -> str:
        if not str(value).isdigit() or str(value) == "0":  # everywhere, not one server
            return "Moddy"
        name = self.servers.get(str(value))
        return _esc(name) if name else _esc(f"{self.words['server']} {value}")

    # -- values ------------------------------------------------------------ #

    def value(self, key: str, value: Any) -> str:
        if isinstance(value, bool):
            return _esc(self.words["yes" if value else "no"])
        if key in SERVER_FIELDS:
            return self.server(value)
        if isinstance(value, dict):
            return self.fields(value)
        if isinstance(value, list):
            if key == "guilds":
                value = [g.get("name") or g.get("id") if isinstance(g, dict) else g for g in value]
            if any(isinstance(item, (dict, list)) for item in value):
                return "".join(f'<div class="row">{self.value("", item)}</div>' for item in value)
            return ", ".join(self.value(key, item) for item in value)
        text = str(value)
        if isinstance(value, str):
            if key in CODE_FIELDS:
                return _esc(self.words["values"].get(text.lower()) or text)
            if re.match(r"https?://\S+$", text):
                return f'<a href="{_esc(text)}" rel="noopener noreferrer">{_esc(text)}</a>'
            if date := self.date(text):
                return _esc(date)
            if key in TEXT_FIELDS:
                return _rich(text)
        return _esc(text)

    @staticmethod
    def shown(row: Mapping[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in row.items()
                if k not in HIDDEN and v is not None and v != "" and v != [] and v != {}}

    def fields(self, row: Mapping[str, Any]) -> str:
        lines = "".join(f"<dt>{_esc(self.label(k))}</dt><dd>{self.value(k, v)}</dd>"
                        for k, v in self.shown(row).items())
        return f"<dl>{lines}</dl>" if lines else ""

    # -- rows -------------------------------------------------------------- #

    def chat(self, rows: Sequence[Mapping[str, Any]], role_key: str) -> str:
        out = []
        for row in rows:
            text = _spoken(row.get("content") if "content" in row else row.get("body"))
            files = ", ".join(str(f) for f in row.get("attachments") or () if f)
            if not text and not files:
                continue
            mine = row.get(role_key, "user") == "user"
            when = row.get("created_at") or row.get("sent_at")
            if isinstance(when, (int, float)):
                when = _moment(when)
            who = self.words["you"] if mine else self.value(role_key, row[role_key])
            head = " · ".join(filter(None, (who, _esc(self.date(str(when)) or "") if when else "")))
            out.append(f'<div class="say{" me" if mine else ""}"><div class="soft">{head}</div>'
                       + (f'<div class="text">{_rich(text)}</div>' if text else "")
                       + (f'<div class="soft">{_esc(files)}</div>' if files else "") + "</div>")
        return "".join(out)

    def card(self, key: str, row: Dict[str, Any], details: str = "") -> str:
        row = dict(row)
        messages = row.pop("messages", None) if key == "ticket_messages" else None
        texts = ""
        for name in TEXT_FIELDS:
            if isinstance(row.get(name), str) and row[name]:
                style = "text title" if name in ("title", "subject") else "text"
                texts += f'<div class="{style}">{_rich(row.pop(name))}</div>'
        body = texts + self.fields(row) + details
        if messages:
            body += f'<div class="sub"></div>{self.chat(messages, "role")}'
        return f'<div class="row">{body}</div>' if body else ""

    def table(self, rows: List[Dict[str, Any]]) -> Optional[str]:
        """Short rows read better side by side. ``None``: they are not short."""
        shown = [self.shown(row) for row in rows]
        columns = list(dict.fromkeys(k for row in shown for k in row))
        if len(rows) < 2 or not 1 <= len(columns) <= 6 or any(
                isinstance(v, (dict, list)) or len(str(v)) > 60
                for row in shown for v in row.values()):
            return None
        head = "".join(f"<th>{_esc(self.label(c))}</th>" for c in columns)
        body = "".join("<tr>" + "".join(
            f"<td>{self.value(c, row[c]) if c in row else ''}</td>" for c in columns) + "</tr>"
            for row in shown)
        return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'

    def rows(self, key: str, rows: List[Dict[str, Any]],
             children: Mapping[str, List[Dict[str, Any]]]) -> str:
        if key in CHATS and key != "ticket_messages":
            return self.chat(rows, "role" if key == "ai_messages" else "author")
        if key not in CHILDREN and key != "ticket_messages" and (table := self.table(rows)):
            return table
        out = []
        for row in rows:
            details = ""
            for child, link in CHILDREN.get(key, ()):
                parent = row.get("submission_id" if key == "form_submissions" else "id")
                mine = [r for r in children.get(child, ()) if r.get(link) == parent]
                if mine and (body := self.rows(child, mine, {})):
                    details += f'<div class="sub">{_esc(self.list_name(child))}</div>{body}'
            out.append(self.card(key, row, details))
        return "".join(out)

    def fold(self, key: str, rows: List[Dict[str, Any]],
             children: Mapping[str, List[Dict[str, Any]]], cut: bool) -> str:
        body = self.rows(key, rows[:ROW_LIMIT], children)
        if not body:
            body = f'<p class="soft">{_esc(self.words["only_json"])}</p>'
        if len(rows) > ROW_LIMIT:
            body += f'<p class="soft">{_esc(self.words["more"].format(n=len(rows) - ROW_LIMIT))}</p>'
        if cut:
            body += f'<p class="soft">{_esc(self.words["cut"])}</p>'
        opened = " open" if len(rows) <= OPEN_ROWS else ""
        return (f'<details class="fold"{opened}><summary>{_esc(self.list_name(key))} '
                f'<span>({len(rows)})</span></summary><div class="rows">{body}</div></details>')


def _moment(value: float) -> str:
    seconds = value / 1000 if value > 1e11 else value
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _newest_first(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for key in ("created_at", "saved_at", "sent_at", "opened_at", "timestamp", "last_seen_at",
                "updated_at", "joined_at"):
        if rows and all(isinstance(row.get(key), str) for row in rows):
            return sorted(rows, key=lambda row: row[key], reverse=True)
    return rows


def _lists(services: Mapping[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Every service flattened into named lists; AltGuard answers one record, whose
    lists are taken out."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for service, data in services.items():
        single = {}
        for name, value in jsonable(data).items():
            if isinstance(value, list) and all(isinstance(row, dict) for row in value):
                out[name] = _with_wording(value) if name == "notifications" else value
            else:
                single[name] = value
        if any(v not in (None, False, 0, "", {}) for k, v in single.items()
               if k != "discord_user_id"):
            out[f"{service}_identity"] = [single]
    return {name: rows for name, rows in out.items() if rows}


def _with_wording(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The notifications as they were read: their text is stored once for everybody,
    with ``{placeholders}``."""
    out = []
    for row in rows:
        variables = row.get("variables") if isinstance(row.get("variables"), dict) else {}
        out.append({**row, **{
            key: _PLACEHOLDER.sub(lambda m: str(variables.get(m[1], m[0])), row[key])
            for key in ("title", "body") if isinstance(row.get(key), str)}})
    return out


def readable_date(value: datetime, words: Mapping[str, Any]) -> str:
    return _Page(words, {}).date(value.astimezone(timezone.utc).isoformat()) or str(value)


def list_names(lists: Iterable[str], words: Mapping[str, Any]) -> List[str]:
    return [words["lists"].get(name) or pretty(name) for name in lists]


def build_page(services: Mapping[str, Any], *, words: Mapping[str, Any],
               servers: Mapping[str, str], title: str, intro: Sequence[str],
               notes: Sequence[str], truncated: Sequence[str] = ()) -> str:
    """The whole page. Slow for a big account: call it in a thread."""
    page = _Page(words, servers)
    lists = _lists(services)
    order = {**SECTIONS, "other": tuple(
        name for name in lists if not any(name in names for names in SECTIONS.values()))}
    children = {child: parent for parent, links in CHILDREN.items() for child, _ in links}

    links, body = [], []
    for section, names in order.items():
        folds = []
        for name in names:
            rows = lists.get(name)
            if not rows:
                continue
            if name in children:
                # Shown with its parent, unless the parent is not in this copy.
                link = dict(CHILDREN[children[name]])[name]
                parent_key = "submission_id" if link == "submission_id" else "id"
                parents = {row.get(parent_key) for row in lists.get(children[name], ())}
                rows = [row for row in rows if row.get(link) not in parents]
                if not rows:
                    continue
            if name not in CHATS:
                rows = _newest_first(rows)
            folds.append(page.fold(name, rows, lists, name in truncated))
        if folds:
            label = _esc(words["sections"][section])
            links.append(f'<a href="#{section}">{label}</a>')
            body.append(f'<h2 id="{section}">{label}</h2>{"".join(folds)}')
    if not body:
        body.append(f'<p>{_esc(words["empty"])}</p>')
    facts = "".join(f'<p class="soft">{_esc(line)}</p>' for line in intro)
    known = "".join(f"<li>{_linked(note)}</li>" for note in notes)
    return (
        f'<!DOCTYPE html><html lang="{_esc(words["lang"])}"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_esc(title)}</title><style>{_CSS}</style></head><body><main>"
        f"<h1>{_esc(title)}</h1>{facts}<nav>{''.join(links)}</nav>{''.join(body)}"
        f'<h2>{_esc(words["about"])}</h2><div class="notice"><ul>{known}</ul></div>'
        "</main></body></html>")
