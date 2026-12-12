"""Voice transcription as an action (P2-02, PLAN §6.5).

The *Transcribe* message menu, the module's persistent *Transcribe* button
and a shade ("transcribe this voice message") run ``transcription.transcribe``.
The service keeps every rule of the module: the size and duration caps, the
per-user throttle, the anti-duplicate guard, the gateway quotas (cost).

One designated message only: the one the surface gives, an id in the
**current** channel, or the message the requester replied to. Never a
message of another channel, never "every voice message here" (P2-21 is the
on-demand perception of voice messages).

Errors carry the service's own messages (``transcription.errors.<code>``);
``ActionResult.native`` holds the :class:`TranscriptionError` (or the
:class:`TranscriptionResult` on success) for the surfaces' own cards.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from services.translate_actions import target_message

#: Transcribed text handed to the model (the card shows the service's cut).
MODEL_TEXT_MAX = 1200


def _error(exc, status: str) -> ActionResult:
    result = ActionResult(status, reason=f"transcription.errors.{exc.code}",
                          reason_vars=dict(exc.params))
    result.native = exc
    return result


class TranscribeParams(BaseModel):
    model_config = {"extra": "forbid"}

    message_id: Optional[int] = Field(None, ge=1,
                                      description="Id of the voice message, in this channel. "
                                                  "Omit to use the message the requester "
                                                  "replied to.")


@action("transcription.transcribe", module=None, params=TranscribeParams, risk=Risk.LOW,
        guild_only=False, private_content=True, timeout_s=120.0,
        keywords=("transcri", "vocal", "voice", "audio", "écoute", "listen"))
async def transcribe(ctx: ActionContext, p: TranscribeParams) -> ActionResult:
    from services.transcription_service import ErrorCode, TranscriptionError

    service = getattr(ctx.bot, "transcription", None)
    if service is None:
        return _error(TranscriptionError(ErrorCode.UNAVAILABLE), "failed")
    message = await target_message(ctx, p.message_id)
    if message is None:
        return _error(TranscriptionError(ErrorCode.NO_AUDIO), "refused")
    try:
        service.preflight(message, requester_id=ctx.actor.id)
    except TranscriptionError as exc:
        return _error(exc, "refused")
    if ctx.via_shade:
        # P2-21: the server's ``voice`` setting, opt-out of the voice's author,
        # the shade's daily cap (shades/voice.py, imported only for a shade).
        from shades import voice
        reason = await voice.action_refusal(ctx, message)
        if reason is not None:
            return ActionResult("refused", reason=reason)

    hook = ctx.extras.get("before_call")
    if hook is not None:
        await hook()
    try:
        transcription = await service.transcribe_message(message, requester_id=ctx.actor.id)
    except TranscriptionError as exc:
        return _error(exc, "failed")

    text = transcription.full_text or transcription.text
    if ctx.via_shade:
        from shades import voice
        if not await voice.action_screen(ctx, text, transcription.duration or 0):
            # Third-party content a guard flagged, or a detector down (§8.9).
            return ActionResult("refused", reason="transcription.errors.shade_guard")
    result = ActionResult(
        "ok", done={"message_id": message.id, "duration_s": round(transcription.duration or 0)},
        data={"text": text[:MODEL_TEXT_MAX], "language": transcription.language,
              "duration_s": round(transcription.duration or 0),
              **({"truncated": True} if len(text) > MODEL_TEXT_MAX else {})})
    result.native = transcription
    return result
