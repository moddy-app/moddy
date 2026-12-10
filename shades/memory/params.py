"""Parameter models of the memory actions (``shades/memory/actions.py``),
imported on first use through ``actions.spec.LazyParams``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["member", "guild", "channel"]
Category = Literal["preference", "fact", "relation", "event", "rule", "style"]


class RememberParams(BaseModel):
    model_config = {"extra": "forbid"}

    level: Level = Field("member", description="'member' = about the requester themself; "
                                               "'guild' = about this server (admins only); "
                                               "'channel' = about this channel")
    category: Category = Field(..., description="preference | fact | relation | event | "
                                                "rule | style")
    key: str = Field(..., min_length=1, max_length=64,
                     description="Short stable name, e.g. 'favorite_game'")
    value: str = Field(..., min_length=1, max_length=300,
                       description="Short value in the member's own words, e.g. 'Valorant'")


class ForgetParams(BaseModel):
    model_config = {"extra": "forbid"}

    level: Level = Field("member", description="Whose note: the requester's ('member'), "
                                               "this server's or this channel's")
    key: str = Field(..., min_length=1, max_length=64, description="The note's key")
