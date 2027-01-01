"""What is on each ``/team`` card — the one table to read (or edit).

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
            Action("sub_view", "t.subscription", "user", emoji=emojis.PREMIUM),
            Action("sub_refresh", "m.refresh_subscription", "user", emoji=emojis.SYNC),
            Action("sub_trial", "m.stripe.trial", "user", ask=("email", "plan", "trial_days"), emoji=emojis.GIFT),
            Action("sub_customer", "m.stripe_create", "user", ask=("email",), emoji=emojis.PERSON_ADD),
            Action("sub_resume", "m.stripe.resume", "user", emoji=emojis.PLAY),
            Action("sub_cancel", "m.stripe.cancel", "user", {"immediate": False}, confirm=True, emoji=emojis.UNDONE),
            Action("sub_cancel_now", "m.stripe.cancel", "user", {"immediate": True},
                   confirm=True, danger=True, emoji=emojis.UNDONE),
            Action("sub_refund", "m.stripe.refund", "user",
                   ask=("payment_intent_id", "amount_cents"), danger=True, emoji=emojis.UNDO),
        )),
        Section("moderation", emojis.LEGAL, (
            Action("user_cases", "mod.case.list", "user", emoji=emojis.FOLDERS),
            Action("user_case_new", "mod.case.create", "user", emoji=emojis.ADD),
            Action("user_sanction", "mod.global.apply", "user", danger=True, emoji=emojis.LEGAL),
            Action("user_sanction_view", "mod.global.view", "target", emoji=emojis.PENDING),
            Action("user_altguard_link", "mod.altguard.link", "user", ask=("guild",), emoji=emojis.LINK),
            Action("user_altguard_on", "mod.altguard.verify", "user", ask=("guild",), emoji=emojis.DONE),
            Action("user_altguard_off", "mod.altguard.unverify", "user", ask=("guild",), emoji=emojis.UNDONE),
        )),
        Section("badges", emojis.VERIFIED, (
            Action("badges", "m.badge", "user", emoji=emojis.VERIFIED_BADGE),
        )),
        Section("mutual", emojis.WEB, (
            Action("user_servers", "t.mutual_servers", "user", emoji=emojis.WEB),
        )),
        Section("notify", emojis.SEND, (
            Action("user_notify", "staff.send", "user", emoji=emojis.SEND),
        )),
        Section("staff", emojis.GROUPS, (
            Action("user_staff", "m.staff", "user", emoji=emojis.GROUPS),
        )),
        Section("privacy", emojis.LOCK, (
            Action("user_privacy", "m.privacy", "user", emoji=emojis.LOCK),
        )),
    )),
    "server": Card("staff.server", "server", sections=(
        Section("invite", emojis.LINK, (
            Action("server_invite", "t.invite", "guild_id", emoji=emojis.LINK),
        )),
        Section("access", emojis.ROLE, (
            Action("server_config", "t.config", here_only=True, emoji=emojis.SETTINGS),
            Action("server_access", "t.access", fixed={"role": "team"}, here_only=True, emoji=emojis.ROLE),
            Action("server_access_manager", "t.access", fixed={"role": "manager"}, here_only=True, emoji=emojis.STAR),
            Action("server_see", "t.see", fixed={"action": "grant"}, here_only=True, emoji=emojis.TEMP_VOICE_SHOW),
            Action("server_unsee", "t.see", fixed={"action": "revoke"}, here_only=True, emoji=emojis.VISIBILITY_OFF),
            Action("server_ticket", "t.ticket", "guild_id", ask=("reason",), emoji=emojis.TICKET),
            Action("server_role", "t.role", "guild_id", ask=("roles",), emoji=emojis.ADD),
            Action("server_role_delete", "t.role_delete", "guild_id", ask=("roles",), danger=True, emoji=emojis.DELETE),
        )),
        Section("moderation", emojis.LEGAL, (
            Action("server_cases", "mod.case.list", "guild_id", emoji=emojis.FOLDERS),
            Action("server_case_new", "mod.case.create", "guild_id", emoji=emojis.ADD),
            Action("server_sanction", "mod.global.apply", "guilds", danger=True, emoji=emojis.LEGAL),
            Action("server_sanction_view", "mod.global.view", "target", emoji=emojis.PENDING),
            Action("server_altguard_link", "mod.altguard.link", "guild", ask=("user",), emoji=emojis.LINK),
            Action("server_altguard_on", "mod.altguard.verify", "guild", ask=("user",), emoji=emojis.DONE),
            Action("server_altguard_off", "mod.altguard.unverify", "guild", ask=("user",), emoji=emojis.UNDONE),
        )),
        Section("customization", emojis.MODDY_SQUARE, (
            Action("server_custom_on", "m.customization.grant", "guild_id", {"action": "add"}, emoji=emojis.GIFT),
            Action("server_custom_off", "m.customization.grant", "guild_id", {"action": "remove"}, emoji=emojis.UNDONE),
            Action("server_custom_list", "m.customization.list", emoji=emojis.WEB),
        )),
        Section("notify", emojis.SEND, (
            Action("server_notify", "staff.send", "server", emoji=emojis.SEND),
            Action("server_notify_owner", "staff.send", "server", {"dm_owner": True}, emoji=emojis.TEMP_VOICE_TRANSFER),
        )),
    )),
    "find": Card("staff.find", actions=(
        Action("sanctions_pending", "mod.global.pending", ask=("status",), emoji=emojis.PENDING),
    ), refresh=False),
    "site": Card("staff.site", actions=(
        Action("banner_new", "m.banner.add", emoji=emojis.BANNER),
        Action("redirect_new", "m.redirect.add", emoji=emojis.LINK),
        Action("banner_off", "m.banner.deactivate", confirm=True, emoji=emojis.VISIBILITY_OFF),
    )),
    "automod": Card("staff.automod", actions=(
        Action("automod_hash", "mod.automod_forget", fixed={"kind": "hash"}, ask=("id",), emoji=emojis.IMAGE),
        Action("automod_reference", "mod.automod_forget", fixed={"kind": "reference"}, ask=("id",), emoji=emojis.TEXT),
        Action("automod_term", "mod.automod_forget", fixed={"kind": "term"}, ask=("id",), emoji=emojis.DICTIONARY),
    )),
    "team": Card("staff.members", actions=(
        Action("team_add", "m.rank", ask=("user", "role"), emoji=emojis.ADD),
        Action("team_page", "t.page", emoji=emojis.WEB),
    )),
    # ------------------------------------------- opened from the hub or `find`
    "case": Card("mod.case.view", "reference", actions=(
        Action("case_comment", "mod.case.note", "reference", {"internal": False}, emoji=emojis.MESSAGE),
        Action("case_note", "mod.case.note", "reference", {"internal": True}, emoji=emojis.NOTE),
        Action("case_edit", "mod.case.edit", "reference", emoji=emojis.EDIT),
        Action("case_sanction", "mod.case.sanction", "reference", emoji=emojis.LEGAL),
        Action("case_revoke", "mod.case.revoke", "reference", emoji=emojis.UNDO),
        Action("case_close", "mod.case.close", "reference", {"status": "closed"}, emoji=emojis.LOCK),
        Action("case_reopen", "mod.case.close", "reference", {"status": "open"}, emoji=emojis.SYNC),
    )),
    # Stopping / resuming the countdown is a button of the panel itself, which
    # knows which of the two makes sense (utils/global_sanction_views.py).
    "global": Card("mod.global.view", "target", actions=(
        Action("global_lift", "mod.global.lift", "target", ask=("reason",), emoji=emojis.UNDO),
    )),
    "banner": Card("m.banner.info", "id", actions=(
        Action("banner_on", "m.banner.activate", "id", emoji=emojis.TEMP_VOICE_SHOW),
        Action("banner_edit", "m.banner.edit", "id", emoji=emojis.EDIT),
        Action("banner_delete", "m.banner.delete", "id", danger=True, emoji=emojis.DELETE),
    )),
    "redirect": Card("m.redirect.info", "id", actions=(
        Action("redirect_edit", "m.redirect.edit", "id", emoji=emojis.EDIT),
        Action("redirect_delete", "m.redirect.delete", "id", danger=True, emoji=emojis.DELETE),
    )),
    "member": Card("m.staff", "user", actions=(
        Action("member_remove", "m.unrank", "user", danger=True, emoji=emojis.TEMP_VOICE_KICK),
    )),
    "interserver": Card("mod.interserver_info", "moddy_id", actions=(
        Action("interserver_delete", "mod.interserver_delete", "moddy_id", danger=True, emoji=emojis.DELETE),
    )),
    "notif": Card("mod.notif", "reference"),
    "altguard": Card("mod.altguard.refusal", "verification_id"),
    "error": Card("d.error", "code"),
}

ACTIONS: Dict[str, Action] = {
    action.key: action for card in CARDS.values() for action in card.every_action()
}
