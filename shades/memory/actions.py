"""Memory actions ``memory.remember`` / ``forget`` / ``list`` (PLAN §9, P2-06).

Declarations only; the rules and handlers are in ``shades/memory/handlers.py``
(imported on first use, Shades RAM budget)."""

from __future__ import annotations

from actions.registry import action
from actions.spec import LazyParams, NoParams, Risk

_KEYWORDS = ("remember", "retiens", "souviens", "rappelle", "mémorise", "memorise", "note",
             "oublie", "forget", "mémoire", "memoire", "memory", "recuerda", "lembra",
             "merk", "erinner", "sais", "know about me")


def _params(name: str) -> LazyParams:
    return LazyParams("shades.memory.params", name)


def _handlers():
    from shades.memory import handlers
    return handlers


@action("memory.remember", module="shades", params=_params("RememberParams"), risk=Risk.LOW,
        surfaces=("shade",), keywords=_KEYWORDS, delegable=False)
async def remember(ctx, params):
    return await _handlers().remember(ctx, params)


@action("memory.forget", module="shades", params=_params("ForgetParams"), risk=Risk.LOW,
        surfaces=("shade",), keywords=_KEYWORDS, delegable=False)
async def forget(ctx, params):
    return await _handlers().forget(ctx, params)


@action("memory.list", module="shades", params=NoParams, risk=Risk.READ,
        surfaces=("shade",), keywords=_KEYWORDS)
async def list_notes(ctx, params):
    return await _handlers().list_notes(ctx, params)
