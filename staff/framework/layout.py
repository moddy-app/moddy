"""What is on each ``/staff`` card — the one table to read (or edit).

A card shows one thing (a user, a server, a case…) and carries the buttons
acting on it. Each :class:`Action` runs an existing staff command with the
thing already filled in, so a button and a command can never disagree.

To add a button: declare the staff command (``staff/commands/``), add an
``Action`` here, then its texts under ``staff.hub.actions.<key>`` in the five
locales. ``tests/test_staff_hub.py`` checks the rest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from utils import emojis


@dataclass(frozen=True)
class Action:
    """One button.

    ``command`` is the identity of the staff command (``type[.group].name``)
    and ``option`` the option receiving what the card is about.
    """
    key: str
    command: str
    option: Optional[str] = None
    #: Options with a value known in advance.
    fixed: Mapping[str, Any] = field(default_factory=dict)
    #: Options asked in a form before running.
    ask: Tuple[str, ...] = ()
    #: Among them, those that must be filled in even if the command has a default.
    need: Tuple[str, ...] = ()
    #: Asks "are you sure?" first (the command does not do it itself).
    confirm: bool = False
    #: Red button.
    danger: bool = False
    #: Only works from inside the server the card is about.
    here_only: bool = False
    emoji: Optional[str] = None


@dataclass(frozen=True)
class Section:
    """A button of the card opening a short list of actions."""
    key: str
    emoji: Optional[str]
    actions: Tuple[Action, ...]


@dataclass(frozen=True)
class Card:
    """``command``/``option`` open the card. ``sections`` fold the actions,
    ``actions`` show them directly (few of them, used together)."""
    command: str
    option: Optional[str] = None
    sections: Tuple[Section, ...] = ()
    actions: Tuple[Action, ...] = ()
    #: False when the card shows nothing that changes.
    refresh: bool = True

    def every_action(self) -> Iterator[Action]:
        for section in self.sections:
            yield from section.actions
        yield from self.actions


CARDS: Dict[str, Card] = {
    # ------------------------------------------------------------- the hub
    "user": Card("staff.user", "user", sections=(
        Section("subscription", emojis.PREMIUM, (
            Action("sub_view", "t.subscription", "user"),
            Action("sub_refresh", "m.refresh_subscription", "user"),
            Action("sub_trial", "m.stripe.trial", "user", ask=("email", "plan", "trial_days")),
            Action("sub_customer", "m.stripe_create", "user", ask=("email",)),
            Action("sub_resume", "m.stripe.resume", "user"),
            Action("sub_cancel", "m.stripe.cancel", "user", {"immediate": False}, confirm=True),
            Action("sub_cancel_now", "m.stripe.cancel", "user", {"immediate": True},
                   confirm=True, danger=True),
            Action("sub_refund", "m.stripe.refund", "user",
                   ask=("payment_intent_id", "amount_cents"), danger=True),
        )),
        Section("moderation", emojis.LEGAL, (
            Action("user_cases", "mod.case.list", "user"),
            Action("user_case_new", "mod.case.create", "user"),
            Action("user_sanction", "mod.global.apply", "user", danger=True),
            Action("user_sanction_view", "mod.global.view", "target"),
            Action("user_altguard_on", "mod.altguard.verify", "user", ask=("guild",)),
            Action("user_altguard_off", "mod.altguard.unverify", "user", ask=("guild",)),
        )),
        Section("badges", emojis.VERIFIED, (
            Action("badge_add", "m.badge", "user", {"action": "add"},
                   ask=("type", "orgs"), need=("type",)),
            Action("badge_remove", "m.badge", "user", {"action": "remove"},
                   ask=("type",), need=("type",)),
            Action("badge_import", "m.badge_import", ask=("file", "json")),
        )),
        Section("mutual", emojis.WEB, (
            Action("user_servers", "t.mutual_servers", "user"),
        )),
        Section("notify", emojis.SEND, (
            Action("user_notify", "staff.send", "user"),
        )),
        Section("staff", emojis.STAFF, (
            Action("user_staff", "m.staff", "user"),
        )),
    )),
    "server": Card("staff.server", "server", sections=(
        Section("invite", emojis.LINK, (
            Action("server_invite", "t.invite", "guild_id"),
        )),
        Section("access", None, (
            Action("server_config", "t.config", here_only=True),
            Action("server_access", "t.access", fixed={"role": "team"}, here_only=True),
            Action("server_access_manager", "t.access", fixed={"role": "manager"}, here_only=True),
            Action("server_see", "t.see", fixed={"action": "grant"}, here_only=True),
            Action("server_unsee", "t.see", fixed={"action": "revoke"}, here_only=True),
            Action("server_ticket", "t.ticket", "guild_id", ask=("reason",)),
            Action("server_role", "t.role", "guild_id", ask=("roles",)),
            Action("server_role_delete", "t.role_delete", "guild_id", ask=("roles",), danger=True),
        )),
        Section("moderation", emojis.LEGAL, (
            Action("server_cases", "mod.case.list", "guild_id"),
            Action("server_case_new", "mod.case.create", "guild_id"),
            Action("server_sanction", "mod.global.apply", "guilds", danger=True),
            Action("server_sanction_view", "mod.global.view", "target"),
            Action("server_altguard_on", "mod.altguard.verify", "guild", ask=("user",)),
            Action("server_altguard_off", "mod.altguard.unverify", "guild", ask=("user",)),
        )),
        Section("customization", emojis.MODDY_SQUARE, (
            Action("server_custom_on", "m.customization.grant", "guild_id", {"action": "add"}),
            Action("server_custom_off", "m.customization.grant", "guild_id", {"action": "remove"}),
            Action("server_custom_list", "m.customization.list"),
        )),
        Section("notify", emojis.SEND, (
            Action("server_notify", "staff.send", "server"),
            Action("server_notify_owner", "staff.send", "server", {"dm_owner": True}),
        )),
    )),
    "find": Card("staff.find", actions=(
        Action("sanctions_pending", "mod.global.pending", ask=("status",)),
    ), refresh=False),
    "site": Card("staff.site", actions=(
        Action("banner_new", "m.banner.add", emoji=emojis.BANNER),
        Action("redirect_new", "m.redirect.add", emoji=emojis.LINK),
        Action("banner_off", "m.banner.deactivate", confirm=True),
    )),
    "automod": Card("staff.automod", actions=(
        Action("automod_hash", "mod.automod_forget", fixed={"kind": "hash"}, ask=("id",)),
        Action("automod_reference", "mod.automod_forget", fixed={"kind": "reference"}, ask=("id",)),
        Action("automod_term", "mod.automod_forget", fixed={"kind": "term"}, ask=("id",)),
    )),
    "team": Card("staff.team", actions=(
        Action("team_add", "m.rank", ask=("user", "role"), emoji=emojis.ADD),
    )),
    # ------------------------------------------- opened from the hub or `find`
    "case": Card("mod.case.view", "reference", actions=(
        Action("case_comment", "mod.case.note", "reference", {"internal": False}),
        Action("case_note", "mod.case.note", "reference", {"internal": True}),
        Action("case_edit", "mod.case.edit", "reference"),
        Action("case_sanction", "mod.case.sanction", "reference"),
        Action("case_revoke", "mod.case.revoke", "reference"),
        Action("case_close", "mod.case.close", "reference", {"status": "closed"}),
        Action("case_reopen", "mod.case.close", "reference", {"status": "open"}),
    )),
    # Stopping / resuming the countdown is a button of the panel itself, which
    # knows which of the two makes sense (utils/global_sanction_views.py).
    "global": Card("mod.global.view", "target", actions=(
        Action("global_lift", "mod.global.lift", "target", ask=("reason",)),
    )),
    "banner": Card("m.banner.info", "id", actions=(
        Action("banner_on", "m.banner.activate", "id"),
        Action("banner_edit", "m.banner.edit", "id"),
        Action("banner_delete", "m.banner.delete", "id", danger=True),
    )),
    "redirect": Card("m.redirect.info", "id", actions=(
        Action("redirect_edit", "m.redirect.edit", "id"),
        Action("redirect_delete", "m.redirect.delete", "id", danger=True),
    )),
    "member": Card("m.staff", "user", actions=(
        Action("member_remove", "m.unrank", "user", danger=True),
    )),
    "interserver": Card("mod.interserver_info", "moddy_id", actions=(
        Action("interserver_delete", "mod.interserver_delete", "moddy_id", danger=True),
    )),
    "notif": Card("mod.notif", "reference"),
    "altguard": Card("mod.altguard.refusal", "verification_id"),
    "error": Card("d.error", "code"),
}

ACTIONS: Dict[str, Action] = {
    action.key: action for card in CARDS.values() for action in card.every_action()
}
