"""`/dev shades catalog` — models per role and tier, catalogue version (P1-09 §5.6).

Entries whose price / model was not checked against the provider are marked
"unverified" (``catalog.json``), as the catalogue itself says.
"""

from __future__ import annotations

from staff.commands.dev.shades._shared import GROUP, GROUP_DESCRIPTION, llm_of, micros
from staff.framework import CommandType, StaffCommand, design, staff_command
from utils import emojis
from utils.i18n import t


async def build_catalog(bot, locale: str):
    L = lambda key, **kw: t(f"staff.dev.shades.catalog.{key}", locale=locale, **kw)  # noqa: E731
    llm = llm_of(bot)
    if llm is None:
        return design.error(L("title"), t("staff.dev.shades.inspect.llm_unavailable",
                                          locale=locale))
    catalog = await llm.catalog()
    by_role = {}
    for entry in sorted(catalog.entries(), key=lambda e: (e.role, e.tier)):
        price = L("price", input=f"`{micros(entry.price_in_micros)}`",
                  output=f"`{micros(entry.price_out_micros)}`")
        line = f"T{entry.tier} · `{entry.provider}:{entry.model}` · {price}"
        if entry.unverified:
            line += f" · **{L('unverified')}**"
        by_role.setdefault(entry.role, []).append(line)
    fields = [{"name": f"`{role}`", "value": "\n".join(lines)} for role, lines in by_role.items()]
    return design.panel("info", L("title"),
                        L("version", version=f"`{catalog.version}`",
                          source=f"`{getattr(catalog, 'source', 'file')}`"),
                        emoji=emojis.INFO, fields=fields, footer=L("footer"))


@staff_command
class ShadesCatalogCommand(StaffCommand):
    command_type = CommandType.DEV
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "catalog"
    description = "The LLM catalogue: model per role and tier, version, unverified entries."
    options = []
    defer = True

    async def execute(self, ctx):
        await ctx.send(view=await build_catalog(ctx.bot, ctx.locale))
