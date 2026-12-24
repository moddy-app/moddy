"""`/staff site` — the banners and the redirect links of moddy.app.

One card: what is shown right now, the lists, and a select on each to open an
entry (edit, activate, delete). See ``staff/framework/layout.py``.
"""

from staff.framework import StaffCommand, staff_command, design, CommandType
from staff.framework import cards
from utils import emojis
from utils.i18n import t

_SHOWN = 8


def _short(text: str, limit: int = 60) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def banner_kind(row, locale: str) -> str:
    return t(f"staff.manage.banner.kinds.{row['type'] or 'custom'}", locale=locale)


@staff_command
class SiteCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "site"
    permission = "banner_manage"
    description = "The website: banners and redirect links."

    async def execute(self, ctx):
        locale = ctx.locale
        await ctx.defer()
        banners = await ctx.bot.db.list_banners()
        redirects = await ctx.bot.db.list_redirects()
        active = next((b for b in banners if b["is_active"]), None)

        def more(rows):
            left = len(rows) - _SHOWN
            return f"\n-# {t('staff.hub.site.more', locale=locale, count=left)}" if left > 0 else ""

        none = f"-# {t('staff.team.none', locale=locale)}"
        fields = [{
            "name": t("staff.hub.site.live", locale=locale),
            "value": (f"{emojis.GREEN_STATUS} **{banner_kind(active, locale)}**\n{_short(active['message'], 300)}"
                      if active else f"-# {t('staff.hub.site.no_live', locale=locale)}"),
        }, {
            "name": f"{t('staff.manage.banner.list_title', locale=locale)} (`{len(banners)}`)",
            "value": "\n".join(f"`{b['id']}` **{banner_kind(b, locale)}** — {_short(b['message'])}"
                               for b in banners[:_SHOWN]) + more(banners) or none,
        }, {
            "name": f"{t('staff.manage.redirect.list_title', locale=locale)} (`{len(redirects)}`)",
            "value": "\n".join(f"`{r['id']}` `{r['domain']}{r['path']}` → `{_short(r['target'])}`"
                               for r in redirects[:_SHOWN]) + more(redirects) or none,
        }]
        view = design.panel("info", t("staff.hub.site.title", locale=locale),
                            fields=fields, emoji=emojis.WEB, accent="primary")
        # One select opens both kinds: banners first, 25 entries at most.
        entries = [("banner", b["id"], _short(b["message"], 90) or banner_kind(b, locale),
                    banner_kind(b, locale), emojis.GREEN_STATUS if b["is_active"] else emojis.BANNER)
                   for b in banners[:12]]
        entries += [("redirect", r["id"], f"{r['domain']}{r['path']}", r["target"], emojis.LINK)
                    for r in redirects[:25 - len(entries)]]
        if entries:
            view.add_item(cards.pick_row(ctx, t("staff.hub.pick.site", locale=locale), entries))
        await ctx.send(view=cards.attach(ctx, view, "site", hidden=() if active else ("banner_off",)))
