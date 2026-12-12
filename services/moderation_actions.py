"""Moderation decisions through a shade (Shades P2-05, PLAN §7.6, RL-03).

Two paths that never meet:

1. **A moderator orders a sanction** ("ban X", by someone who holds the
   right): a classic action, Guard + isolated judge + the server's
   confirmation mode (P2-01). The sanction is recorded as a case like a
   ``/ban`` ("via <shade>, ordered by X"), with the usual DM and appeal.

   | Action | Risk | Rights (member and bot) |
   |---|---|---|
   | ``moderation.warn`` | HIGH | Moderate Members (bot: none) |
   | ``moderation.timeout`` | HIGH | Moderate Members |
   | ``moderation.kick`` | HIGH, always confirmed | Kick Members |
   | ``moderation.ban`` | CRITICAL, always confirmed | Ban Members |
   | ``moderation.unban`` | HIGH | Ban Members |

   None of them is **delegable**: a member without the right gets a refusal,
   never an approval request ("Moddy, ban X, il m'a insulté" by a member
   sanctions nobody). Shade surface only: the slash commands and the
   dashboard keep their own paths. No inverse (``undo``): a ban or a kick
   cannot be taken back cleanly, a warn is a case, and an early end to a
   timeout is a moderator's decision of its own.

2. **The shade thinks a message is a problem** (on its own, or because a
   member says so): it decides nothing. ``automod.review_message`` only
   *submits* the message to the automod pipeline, which judges it alone —
   the message, its context in its own channel, the server's rules — never
   the reporter's words nor the shade's opinion. ``LOW``: it sanctions
   nothing by itself. Needs the automod module running with its
   ``features.shade_decisions`` switch on (off by default). Ten reports of
   one message are one review; a member has a report limit and loses the
   right to report for a while when their reports keep being rejected
   (``services/automod_review.py``).

Declarations only here; the handlers and parameter models are imported on
first use (``services/moderation_actions_impl.py``,
``services/automod_review.py``) to keep the Shades RAM budget.
"""

from __future__ import annotations

from actions.registry import action
from actions.spec import ActionContext, LazyParams, Risk

#: Discord's longest timeout (28 days), in minutes.
TIMEOUT_MAX_MINUTES = 28 * 24 * 60

SANCTION_KEYWORDS = ("ban", "bannis", "bannir", "banea", "banir", "bann", "kick", "expulse",
                     "exclu", "timeout", "mute", "tais", "silence", "warn", "avert",
                     "advert", "verwarn", "sanction", "unban", "débann", "deban")
REPORT_KEYWORDS = ("signal", "report", "insult", "automod", "modér", "moder", "denunci",
                   "melde", "toxique", "toxic", "harcèle", "harass")


def _params(name: str) -> LazyParams:
    return LazyParams("services.moderation_actions_impl", name)


def _lazy(module: str, name: str):
    """A handler that imports the implementation on its first call."""

    async def handler(ctx: ActionContext, params):
        import importlib

        return await getattr(importlib.import_module(module), name)(ctx, params)

    handler.__name__ = handler.__qualname__ = name
    return handler


_IMPL = "services.moderation_actions_impl"
_SANCTION = dict(module=None, scope="guild", surfaces=("shade",), delegable=False,
                 keywords=SANCTION_KEYWORDS)

action("moderation.warn", params=_params("SanctionParams"), risk=Risk.HIGH,
       member_perms=("moderate_members",), targets=("member_id",),
       **_SANCTION)(_lazy(_IMPL, "warn"))
action("moderation.timeout", params=_params("TimeoutParams"), risk=Risk.HIGH,
       member_perms=("moderate_members",), bot_perms=("moderate_members",),
       targets=("member_id",), **_SANCTION)(_lazy(_IMPL, "timeout"))
action("moderation.kick", params=_params("SanctionParams"), risk=Risk.HIGH,
       always_confirm=True, member_perms=("kick_members",), bot_perms=("kick_members",),
       targets=("member_id",), **_SANCTION)(_lazy(_IMPL, "kick"))
action("moderation.ban", params=_params("SanctionParams"), risk=Risk.CRITICAL,
       always_confirm=True, member_perms=("ban_members",), bot_perms=("ban_members",),
       targets=("member_id",), **_SANCTION)(_lazy(_IMPL, "ban"))
action("moderation.unban", params=_params("UnbanParams"), risk=Risk.HIGH,
       member_perms=("ban_members",), bot_perms=("ban_members",),
       **_SANCTION)(_lazy(_IMPL, "unban"))

action("automod.review_message", module="automod_ai",
       params=LazyParams("services.automod_review", "ReviewParams"), risk=Risk.LOW,
       # The reporter must see the message where it is (never a probe into a
       # channel they cannot read); so must the bot, to fetch it.
       member_perms=("view_channel", "read_message_history"),
       bot_perms=("view_channel", "read_message_history"),
       scope="channel", channel_param="channel_id", surfaces=("shade",), delegable=False,
       keywords=REPORT_KEYWORDS)(_lazy("services.automod_review", "review_message"))


__all__ = ["TIMEOUT_MAX_MINUTES", "SANCTION_KEYWORDS", "REPORT_KEYWORDS"]
