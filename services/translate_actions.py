"""Translation as actions (P2-02, PLAN §6.5): ``/translate``, the *Translate*
message menu and a shade ("translate that into English") share these.

The rules are the command's (``cogs/translate.py``), reused as they are: the
per-user limit (20 a minute, shared by every surface), 3000 characters,
mentions neutralised, DeepL through the gateway, the target language from
the requester's Discord language by default. The refusal reasons are the
command's own keys (``commands.translate.errors.*``).

A surface that shows a loading message before the DeepL call passes a hook
in ``ctx.extras["before_call"]``: it runs after every local check, so a
refused request never leaves a loading message behind.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

TEXT_MAX = 3000
#: Translated text handed to the model (the slash card gets it whole).
MODEL_TEXT_MAX = 1200

#: The DeepL targets the slash command offers.
Target = Literal["EN-US", "EN-GB", "FR", "DE", "ES", "IT", "PT-PT", "PT-BR", "NL", "PL", "RU",
                 "JA", "ZH", "KO", "TR", "SV", "DA", "NO", "FI", "EL", "CS", "RO", "HU", "UK",
                 "BG"]

KEYWORDS = ("translat", "tradu", "übersetz", "ubersetz")
TO_DESCRIPTION = ("Target language as a DeepL code (EN-US, FR, DE, ES...). Omit to use the "
                  "requester's own language.")


def refused(code: str, status: str = "refused", **reason_vars) -> ActionResult:
    return ActionResult(status, reason=f"commands.translate.errors.{code}",
                        reason_vars=reason_vars)


async def _translate(ctx: ActionContext, text: str, to: Optional[str]) -> ActionResult:
    """The command's translation, step by step (``Translate._perform_translation``)."""
    cog = ctx.bot.get_cog("Translate") if hasattr(ctx.bot, "get_cog") else None
    if cog is None:
        return refused("api_error", status="failed")
    can_use, remaining = await cog.check_rate_limit(ctx.actor.id)
    if not can_use:
        return refused("rate_limit", seconds=remaining)
    if len(text) > TEXT_MAX:
        return refused("too_long")
    sanitized = cog.sanitize_mentions(text, ctx.guild)
    target = to or cog.locale_to_deepl_lang(ctx.locale or "en-US")
    gateway = getattr(ctx.bot, "gateway", None)
    if not gateway or not gateway.deepl_available():
        return refused("api_error", status="failed")

    hook = ctx.extras.get("before_call")
    if hook is not None:
        await hook()
    translated = await cog.translate_via_gateway(sanitized, target, user_id=ctx.actor.id)
    if not translated:
        return refused("api_error", status="failed")
    source = translated.get("detected_source_language") or "?"
    text_out = translated["text"]
    result = ActionResult("ok", done={"source": source, "target": target, "chars": len(text)},
                          data={"source": source, "target": target,
                                "text": text_out[:MODEL_TEXT_MAX],
                                **({"truncated": True} if len(text_out) > MODEL_TEXT_MAX
                                   else {})})
    result.native = {"original": sanitized, "text": text_out, "source": source,
                     "target": target}
    return result


class TranslateTextParams(BaseModel):
    model_config = {"extra": "forbid"}

    # No max_length here: the handler refuses > TEXT_MAX with the command's
    # own message, after the rate limit, exactly as /translate always did.
    text: str = Field(..., min_length=1,
                      description=f"The exact text to translate (at most {TEXT_MAX} "
                                  "characters).")
    to: Optional[Target] = Field(None, description=TO_DESCRIPTION)


@action("translate.text", module=None, params=TranslateTextParams, risk=Risk.LOW,
        guild_only=False, private_content=True, keywords=KEYWORDS, timeout_s=30.0)
async def translate_text(ctx: ActionContext, p: TranslateTextParams) -> ActionResult:
    return await _translate(ctx, p.text, p.to)


class TranslateMessageParams(BaseModel):
    model_config = {"extra": "forbid"}

    message_id: Optional[int] = Field(None, ge=1,
                                      description="Id of a message of this channel. Omit to "
                                                  "use the message the requester replied to.")
    to: Optional[Target] = Field(None, description=TO_DESCRIPTION)


async def target_message(ctx: ActionContext, message_id: Optional[int]):
    """The message an action works on: given by the surface, else fetched in
    ``ctx.channel`` (never another channel), else None."""
    given = ctx.extras.get("message")
    wanted = message_id or ctx.reply_to_id
    if given is not None and (wanted is None or getattr(given, "id", None) == wanted):
        return given
    if wanted is None or ctx.channel is None or not hasattr(ctx.channel, "fetch_message"):
        return None
    try:
        return await ctx.channel.fetch_message(wanted)
    except Exception:  # noqa: BLE001 - gone, hidden or Discord down: no message
        return None


@action("translate.message", module=None, params=TranslateMessageParams, risk=Risk.LOW,
        guild_only=False, private_content=True, keywords=KEYWORDS, timeout_s=30.0)
async def translate_message(ctx: ActionContext, p: TranslateMessageParams) -> ActionResult:
    message = await target_message(ctx, p.message_id)
    content = (getattr(message, "content", None) or "").strip() if message is not None else ""
    if not content:
        return refused("no_content")
    return await _translate(ctx, message.content, p.to)
