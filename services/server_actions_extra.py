"""More server actions (Shades P2-22): purge, lock, invites pause, nicknames,
voice, threads, invites, blocked words.

Declared like the P2-04 actions (``services/server_actions.py``, read its
docstring first: the same rules hold here) and run through the runner: the
Guard checks permissions **where Discord checks them**, the hierarchy of every
``targets`` parameter, and a shade's request goes through the policy, the
judge (``HIGH``+) and the server's confirmation mode.

| Action | Risk | Undo |
|---|---|---|
| ``messages.purge`` | HIGH | — (deleted messages do not come back) |
| ``channels.lock`` / ``channels.unlock`` | HIGH | each other |
| ``server.pause_invites`` / ``server.resume_invites`` | HIGH | each other |
| ``members.set_nickname`` | MEDIUM | ``members.revert_nickname`` |
| ``voice.move`` / ``voice.disconnect`` | MEDIUM | — |
| ``threads.create`` | LOW | — |
| ``invites.create`` | LOW | — |
| ``blocked_words.add`` / ``blocked_words.remove`` | MEDIUM | each other |
| ``blocked_words.list`` | READ (Manage Server) | — |

Rules held by the code:

- ``messages.purge`` keeps **no content** in its snapshot (counts per
  author only), never deletes a pinned message unless asked, never the
  request itself, and only messages younger than 14 days (Discord's bulk
  delete limit: older ones would be deleted one by one, minutes of calls).
- ``channels.lock`` denies writing to ``@everyone`` (messages, threads); a
  role with its own *allow* overwrite still writes (said in ``data``).
- ``server.pause_invites`` uses Discord's own incident actions (at most 24 h).
- ``blocked_words.*`` keep **one** Discord AutoMod keyword rule, created by
  Moddy and named :data:`BLOCKED_WORDS_RULE`; another rule is never touched.
- Names written by a shade (nickname, thread name) pass the output
  moderation; blocked words do not (they are offensive by nature and never
  posted by Moddy).
"""

from __future__ import annotations

from actions.registry import action
from actions.spec import ActionContext, LazyParams, Risk
from actions.undo import UNDO_SURFACES, UndoParams

#: The AutoMod rule ``blocked_words.*`` keep (one per server).
BLOCKED_WORDS_RULE = "Moddy — blocked words"
#: Discord: "keyword_filter: maximum of 1000 entries, each up to 60 characters".
BLOCKED_WORDS_MAX = 1000
BLOCKED_WORD_MAX_LEN = 60
#: Discord: incident actions are paused for 24 hours at most.
PAUSE_MAX_HOURS = 24
#: Discord bulk delete: messages younger than two weeks only.
PURGE_MAX_AGE_DAYS = 14
PURGE_MAX = 100
#: Messages read to find ``count`` matching ones (author / text filters).
PURGE_SCAN = 500
#: What ``channels.lock`` denies to @everyone.
LOCK_PERMISSIONS = ("send_messages", "send_messages_in_threads", "create_public_threads",
                    "create_private_threads")

PURGE_KEYWORDS = ("purge", "nettoi", "nettoy", "efface", "supprime les", "supprimer les",
                  "derniers messages", "clear", "delete messages", "borra", "limpia", "apaga",
                  "limpa", "lösch", "losch", "aufräum")
LOCK_KEYWORDS = ("verrouill", "lock", "ferme le salon", "bloque le salon", "bloquea",
                 "trava", "tranca", "sperr", "unlock", "déverrouill", "deverrouill",
                 "rouvr", "desbloque", "destrava", "entsperr")
PAUSE_KEYWORDS = ("raid", "invitation", "invite", "pause", "lockdown", "convite", "einladung",
                  "invitación", "invitacion", "dm", "mp", "messages privés")
NICK_KEYWORDS = ("pseudo", "surnom", "nickname", "nick", "apodo", "apelido", "spitzname",
                 "renomme", "rename")
VOICE_KEYWORDS = ("vocal", "voice", "voz", "sprach", "déplace", "deplace", "move", "mueve",
                  "move", "verschieb", "déconnecte", "deconnecte", "disconnect", "desconecta",
                  "trennen", "kick du vocal")
THREAD_KEYWORDS = ("fil", "thread", "hilo", "tópico", "topico", "faden")
INVITE_KEYWORDS = ("invitation", "invite", "lien d'invitation", "invitación", "convite",
                   "einladung", "link")
WORD_KEYWORDS = ("mot", "word", "palabra", "palavra", "wort", "interdi", "bloqu", "ban le mot",
                 "blacklist", "filtre", "filter", "prohib", "proib", "verbiet", "automod")


def _params(name: str) -> LazyParams:
    return LazyParams("services.server_action_extra_params", name)


PurgeParams = _params("PurgeParams")
LockParams = _params("LockParams")
PauseInvitesParams = _params("PauseInvitesParams")
ResumeInvitesParams = _params("ResumeInvitesParams")
NicknameParams = _params("NicknameParams")
VoiceMoveParams = _params("VoiceMoveParams")
VoiceDisconnectParams = _params("VoiceDisconnectParams")
ThreadParams = _params("ThreadParams")
InviteParams = _params("InviteParams")
WordsParams = _params("WordsParams")
ListWordsParams = _params("ListWordsParams")


def _lazy(name: str):
    """A handler that imports the implementation on its first call."""

    async def handler(ctx: ActionContext, params):
        from services import server_actions_extra_impl as impl

        return await getattr(impl, name)(ctx, params)

    handler.__name__ = handler.__qualname__ = name
    return handler


action("messages.purge", params=PurgeParams, risk=Risk.HIGH, module=None,
       member_perms=("manage_messages", "read_message_history"),
       bot_perms=("manage_messages", "read_message_history"), scope="channel",
       channel_param="channel_id", timeout_s=30.0, keywords=PURGE_KEYWORDS)(_lazy("purge"))
action("channels.lock", params=LockParams, risk=Risk.HIGH, module=None,
       member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="channel",
       channel_param="channel_id", undo="channels.unlock", undo_params="same",
       keywords=LOCK_KEYWORDS)(_lazy("lock_channel"))
action("channels.unlock", params=LockParams, risk=Risk.HIGH, module=None,
       member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="channel",
       channel_param="channel_id", undo="channels.lock", undo_params="same",
       keywords=LOCK_KEYWORDS)(_lazy("unlock_channel"))
action("server.pause_invites", params=PauseInvitesParams, risk=Risk.HIGH, module=None,
       member_perms=("manage_guild",), bot_perms=("manage_guild",), scope="guild",
       undo="server.resume_invites", undo_params="same",
       keywords=PAUSE_KEYWORDS)(_lazy("pause_invites"))
action("server.resume_invites", params=ResumeInvitesParams, risk=Risk.HIGH, module=None,
       member_perms=("manage_guild",), bot_perms=("manage_guild",), scope="guild",
       keywords=PAUSE_KEYWORDS)(_lazy("resume_invites"))
action("members.set_nickname", params=NicknameParams, risk=Risk.MEDIUM, module=None,
       member_perms=("manage_nicknames",), bot_perms=("manage_nicknames",), scope="guild",
       targets=("member_id",), undo="members.revert_nickname",
       keywords=NICK_KEYWORDS)(_lazy("set_nickname"))
action("members.revert_nickname", params=UndoParams, risk=Risk.MEDIUM, module=None,
       surfaces=UNDO_SURFACES, keywords=NICK_KEYWORDS)(_lazy("revert_nickname"))
# Move Members is checked in the handler, on the channels involved (Discord
# checks it there); the destination is the action's channel.
action("voice.move", params=VoiceMoveParams, risk=Risk.MEDIUM, module=None,
       member_perms=("move_members",), bot_perms=("move_members", "connect"), scope="channel",
       channel_param="channel_id", targets=("member_id",), unranked_targets=("member_id",),
       keywords=VOICE_KEYWORDS)(_lazy("voice_move"))
action("voice.disconnect", params=VoiceDisconnectParams, risk=Risk.MEDIUM, module=None,
       targets=("member_id",), unranked_targets=("member_id",),
       keywords=VOICE_KEYWORDS)(_lazy("voice_disconnect"))
action("threads.create", params=ThreadParams, risk=Risk.LOW, module=None,
       member_perms=("create_public_threads",),
       bot_perms=("create_public_threads", "send_messages_in_threads"), scope="channel",
       channel_param="channel_id", keywords=THREAD_KEYWORDS)(_lazy("create_thread"))
action("invites.create", params=InviteParams, risk=Risk.LOW, module=None,
       member_perms=("create_instant_invite",), bot_perms=("create_instant_invite",),
       scope="channel", channel_param="channel_id",
       keywords=INVITE_KEYWORDS)(_lazy("create_invite"))
action("blocked_words.add", params=WordsParams, risk=Risk.MEDIUM, module=None,
       member_perms=("manage_guild",), bot_perms=("manage_guild",), scope="guild",
       undo="blocked_words.remove", undo_params="same",
       keywords=WORD_KEYWORDS)(_lazy("add_blocked_words"))
action("blocked_words.remove", params=WordsParams, risk=Risk.MEDIUM, module=None,
       member_perms=("manage_guild",), bot_perms=("manage_guild",), scope="guild",
       undo="blocked_words.add", undo_params="same",
       keywords=WORD_KEYWORDS)(_lazy("remove_blocked_words"))
action("blocked_words.list", params=ListWordsParams, risk=Risk.READ, module=None,
       member_perms=("manage_guild",), bot_perms=("manage_guild",), scope="guild",
       keywords=WORD_KEYWORDS)(_lazy("list_blocked_words"))


__all__ = ["BLOCKED_WORDS_RULE", "BLOCKED_WORDS_MAX", "BLOCKED_WORD_MAX_LEN", "LOCK_PERMISSIONS",
           "PAUSE_MAX_HOURS", "PURGE_MAX", "PURGE_MAX_AGE_DAYS", "PURGE_SCAN"]
