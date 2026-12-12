"""Action ``server.search_messages`` (PLAN §9.5, P2-07).

Declaration only; the rules are in ``shades/search.py`` (pure) and the
Discord call, cache and quota in ``services/message_search.py`` (both
imported on first use, Shades RAM budget).

READ, shade surface only: a member already has Discord's own search. The
handler filters every result to what the requester reads **and** what the
audience of the answer's channel may see; it never needs ``sensitivity``.
"""

from __future__ import annotations

from actions.registry import action
from actions.spec import LazyParams, Risk

_KEYWORDS = ("search", "cherche", "recherche", "find", "trouve", "souviens", "remember",
             "rappelle", "dit", "said", "parlé", "talked", "quand", "when", "message",
             "messages", "busca", "procura", "suche", "semaine dernière", "last week")


@action("server.search_messages", module="shades",
        params=LazyParams("shades.search", "SearchParams"), risk=Risk.READ,
        surfaces=("shade",), keywords=_KEYWORDS, timeout_s=12.0,
        # Excerpts of other members' messages: kept out of action_runs
        # (only their length is audited; erasure does not reach that table).
        private_content=True)
async def search_messages(ctx, params):
    from services import message_search

    return await message_search.search(ctx, params)
