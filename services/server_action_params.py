"""Parameter models of the server actions (P2-04).

Imported on first use only (``actions.spec.LazyParams``): the declarations in
``services/server_actions.py`` name them, the runner and the tool adapter load
them when a server action is first validated or described.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Literal, Optional

import discord
from pydantic import BaseModel, Field, field_validator, model_validator

from services.server_actions import NEVER_GRANTED, NEVER_IN_OVERWRITE


def _valid_flag(name: str) -> str:
    if not isinstance(name, str) or name not in discord.Permissions.VALID_FLAGS:
        raise ValueError(f"unknown permission {str(name)[:40]!r}")
    return name


def _flags(values: Any, *, forbidden: Iterable[str] = ()) -> List[str]:
    out: List[str] = []
    for value in values or []:
        name = _valid_flag(value)
        if name in forbidden:
            raise ValueError(f"{name} cannot be set here")
        if name not in out:
            out.append(name)
    return out


#: Every parameter model: unknown keys refused; validators built on first use,
#: not at import (Shades RAM budget, docs/infra/RAILWAY.md).
_CFG = {"extra": "forbid", "defer_build": True}


_COLOR = r"^#?[0-9a-fA-F]{6}$"


class CreateChannelParams(BaseModel):
    model_config = _CFG
    name: str = Field(..., min_length=1, max_length=100, description="Channel name")
    kind: Literal["text", "voice", "category"] = Field("text", description="Channel type")
    category_id: Optional[int] = Field(None, gt=0, description="Category to create it in")
    topic: Optional[str] = Field(None, max_length=1024, description="Topic (text channels)")


class EditChannelParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    topic: Optional[str] = Field(None, max_length=1024)
    slowmode_seconds: Optional[int] = Field(None, ge=0, le=21600)
    nsfw: Optional[bool] = None
    category_id: Optional[int] = Field(None, gt=0, description="Move it to this category")


class ChannelParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)


class SetPermissionsParams(BaseModel):
    model_config = _CFG
    channel_id: int = Field(..., gt=0)
    target_id: int = Field(..., gt=0, description="Role or member id; the server id for @everyone")
    allow: List[str] = Field(default_factory=list, description="Permissions to allow")
    deny: List[str] = Field(default_factory=list, description="Permissions to deny")
    reset: List[str] = Field(default_factory=list, description="Permissions back to neutral")

    @field_validator("allow", "deny", "reset", mode="before")
    @classmethod
    def _names(cls, value: Any) -> List[str]:
        return _flags(value, forbidden=NEVER_IN_OVERWRITE)

    @model_validator(mode="after")
    def _distinct(self):
        lists = [set(self.allow), set(self.deny), set(self.reset)]
        if not any(lists):
            raise ValueError("nothing to change")
        if (lists[0] & lists[1]) or (lists[0] & lists[2]) or (lists[1] & lists[2]):
            raise ValueError("a permission is in two lists")
        return self


class CreateRoleParams(BaseModel):
    model_config = _CFG
    name: str = Field(..., min_length=1, max_length=100)
    color: Optional[str] = Field(None, pattern=_COLOR, description="#RRGGBB")
    hoist: bool = Field(False, description="Shown separately in the member list")
    mentionable: bool = False


class EditRoleParams(BaseModel):
    model_config = _CFG
    role_id: int = Field(..., gt=0)
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    color: Optional[str] = Field(None, pattern=_COLOR)
    hoist: Optional[bool] = None
    mentionable: Optional[bool] = None
    permissions_add: List[str] = Field(default_factory=list)
    permissions_remove: List[str] = Field(default_factory=list)

    @field_validator("permissions_add", mode="before")
    @classmethod
    def _add(cls, value: Any) -> List[str]:
        return _flags(value, forbidden=NEVER_GRANTED)

    @field_validator("permissions_remove", mode="before")
    @classmethod
    def _remove(cls, value: Any) -> List[str]:
        return _flags(value)

    @model_validator(mode="after")
    def _distinct(self):
        if set(self.permissions_add) & set(self.permissions_remove):
            raise ValueError("a permission is both added and removed")
        return self


class RoleParams(BaseModel):
    model_config = _CFG
    role_id: int = Field(..., gt=0)


class MemberRoleParams(BaseModel):
    model_config = _CFG
    member_id: int = Field(..., gt=0)
    role_id: int = Field(..., gt=0)


class FindRoleParams(BaseModel):
    model_config = _CFG
    name: str = Field(..., min_length=1, max_length=100,
                      description="The role's name, or part of it (case ignored)")


class FindMemberParams(BaseModel):
    model_config = _CFG
    name: str = Field(..., min_length=1, max_length=100,
                      description="The member's display name, nickname or username, or the "
                                  "start of it (case ignored)")


class PinParams(BaseModel):
    model_config = _CFG
    message_id: int = Field(..., gt=0)
    channel_id: Optional[int] = Field(None, gt=0, description="Defaults to this channel")


class AnnounceParams(BaseModel):
    model_config = _CFG
    text: str = Field(..., min_length=1, max_length=1900)
    channel_id: Optional[int] = Field(None, gt=0, description="Defaults to this channel")
    ping: Literal["none", "everyone", "here", "role"] = Field(
        "none", description="Mass mention, ONLY when the requester explicitly asked for it")
    role_id: Optional[int] = Field(None, gt=0, description="Role to ping when ping=role")

    @model_validator(mode="after")
    def _role(self):
        if self.ping == "role" and self.role_id is None:
            raise ValueError("ping=role needs role_id")
        if self.ping != "role" and self.role_id is not None:
            raise ValueError("role_id is only for ping=role")
        return self
