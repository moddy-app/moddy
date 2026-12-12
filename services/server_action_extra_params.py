"""Parameter models of the P2-22 server actions (``services/server_actions_extra.py``).

Imported on first use only (``actions.spec.LazyParams``).
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from services.server_actions_extra import (BLOCKED_WORD_MAX_LEN, PAUSE_MAX_HOURS, PURGE_MAX)

#: Unknown keys refused; validators built on first use (Shades RAM budget).
_CFG = {"extra": "forbid", "defer_build": True}


class PurgeParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0, description="Channel to clean")
    count: int = Field(..., ge=1, le=PURGE_MAX, description="How many messages to delete")
    author_id: Optional[int] = Field(None, gt=0, description="Only this member's messages")
    contains: Optional[str] = Field(None, min_length=1, max_length=100,
                                    description="Only messages containing this text")
    include_pinned: bool = Field(False, description="Also delete pinned messages")


class LockParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)


class PauseInvitesParams(BaseModel):
    model_config = _CFG
    hours: int = Field(PAUSE_MAX_HOURS, ge=1, le=PAUSE_MAX_HOURS,
                       description="How long, in hours (24 at most)")
    invites: bool = Field(True, description="Pause invites: nobody can join")
    dms: bool = Field(False, description="Also pause direct messages between members")

    @model_validator(mode="after")
    def _something(self):
        if not (self.invites or self.dms):
            raise ValueError("pause invites, DMs or both")
        return self


class ResumeInvitesParams(BaseModel):
    model_config = _CFG
    invites: bool = True
    dms: bool = True


class NicknameParams(BaseModel):
    model_config = _CFG
    member_id: int = Field(..., gt=0)
    nickname: Optional[str] = Field(None, max_length=32,
                                    description="New nickname; empty = back to their name")

    @field_validator("nickname")
    @classmethod
    def _strip(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        return value or None


class VoiceMoveParams(BaseModel):
    model_config = _CFG
    member_id: int = Field(..., gt=0)
    channel_id: int = Field(..., gt=0, description="Voice channel to move them to")


class VoiceDisconnectParams(BaseModel):
    model_config = _CFG
    member_id: int = Field(..., gt=0)


class ThreadParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)
    name: str = Field(..., min_length=1, max_length=100)
    message_id: Optional[int] = Field(None, gt=0, description="Start it from this message")
    private: bool = Field(False, description="Private thread (invited members only)")


class InviteParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)
    max_age_hours: int = Field(24, ge=1, le=168, description="Valid for (hours, 7 days at most)")
    max_uses: int = Field(0, ge=0, le=100, description="0 = no limit")


class WordsParams(BaseModel):
    model_config = _CFG
    words: List[str] = Field(..., min_length=1, max_length=20)

    @field_validator("words")
    @classmethod
    def _clean(cls, values: List[str]) -> List[str]:
        out: List[str] = []
        for value in values:
            word = " ".join(str(value or "").split()).casefold()
            if not word:
                continue
            if len(word) > BLOCKED_WORD_MAX_LEN:
                raise ValueError(f"a word is {BLOCKED_WORD_MAX_LEN} characters at most")
            if word not in out:
                out.append(word)
        if not out:
            raise ValueError("no word")
        return out


class ListWordsParams(BaseModel):
    model_config = _CFG
