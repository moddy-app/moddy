"""The screens of every language -> one page, which needs nothing but itself."""

from __future__ import annotations

import base64
import html
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from devtools.preview.assets import Assets
from devtools.preview.components import Renderer
from devtools.preview.context import Names, RenderContext
from devtools.preview.page import LAYOUT_JS, THEMES, prefetch, themed
from devtools.preview.payload import Rendered

HERE = Path(__file__).parent
WIDTH = 720
_IMAGE = re.compile(r'src="(data:image/[^"]+)"')


def same(data: Any) -> str:
    """What a screen says, without what changes at each run (ids, dates)."""
    text = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return re.sub(r"\d{15,}|<t:\d+|\b[0-9a-f]{32}\b", "0", text)


class _Page:
    def __init__(self, assets: Assets, names: Dict[str, Dict]) -> None:
        self.assets, self.images = assets, {}
        self.names = Names()
        self.names.users.update(names["users"])
        self.names.roles.update({k: tuple(v) for k, v in names["roles"].items()})
        self.names.channels.update({k: tuple(v) for k, v in names["channels"].items()})

    def draw(self, screen: Dict, locale: str) -> Dict[str, str]:
        """The HTML of a screen in both themes, its pictures kept once for the page."""
        files = {name: base64.b64decode(data) for name, data in screen.get("files", {}).items()}
        message = Rendered(screen["data"], files)
        out = {}
        for theme in ("dark", "light"):
            version = themed([message], theme, "auto")
            prefetch(self.assets, version)
            ctx = RenderContext(assets=self.assets, names=self.names, locale=locale, user_name="Olivia",
                                ephemeral=bool((screen["data"].get("flags") or 0) & 64))
            body = "".join(Renderer(ctx).draw(m) for m in version)
            out[theme] = _IMAGE.sub(self._once, body)
        return out

    def _once(self, match: "re.Match") -> str:
        ident = self.images.setdefault(match[1], len(self.images))
        return f'data-img="{ident}"'


def build(module: str, walks: Dict[str, Dict], before: Optional[Dict[str, Dict]] = None) -> str:
    """``walks``: language -> what the walk found (see ``__main__``).
    ``before``: the same thing, from the version to compare with."""
    assets = Assets()
    names: Dict[str, Dict] = {"users": {}, "roles": {}, "channels": {}}
    for walk in [*(before or {}).values(), *walks.values()]:
        for kind, known in names.items():
            known.update(walk["names"][kind])
    page = _Page(assets, names)
    screens: Dict[str, Dict] = {}
    try:
        for locale, walk in walks.items():
            for key, screen in walk["screens"].items():
                entry = screens.setdefault(key, {
                    **{k: screen[k] for k in ("title", "group", "note", "kind", "variant", "links")},
                    "html": {}, "before": {}, "problems": []})
                entry["problems"] += [f"{locale}: {p}" for p in screen["problems"]]
                if locale not in ("fr", "en-US"):
                    continue  # the other languages are checked, not drawn
                entry["html"][locale] = page.draw(screen, locale)
                if before is None:
                    continue
                old = before.get(locale, {}).get("screens", {}).get(key)
                if old is None:
                    entry["new"] = True
                elif same(old["data"]) != same(screen["data"]):
                    entry["before"][locale] = page.draw(old, locale)
        fonts = assets.font_css()
    finally:
        assets.close()
    gone = sorted({key for walk in (before or {}).values() for key in walk["screens"]} - set(screens))
    for warning in assets.warnings:
        print(f"warning: {warning}")
    themes = "".join(".theme-%s{%s--width:%dpx}" % (
        t, "".join(f"--{k}:{v};" for k, v in THEMES[t].items()), WIDTH) for t in ("dark", "light"))
    discord = (HERE.parent / "preview" / "style.css").read_text()
    # The client's rules on the page itself go to the box of each screen.
    discord = discord.replace("html, body { margin: 0; padding: 0; }\nhtml { font-size: 16px; }\nbody {",
                              ".client {")
    assert ".client {" in discord, "devtools/preview/style.css changed: see devtools/board/render.py"
    data = {"screens": list(screens.values()), "images": list(page.images), "css": themes + discord,
            "gone": gone}
    title = f"{module.replace('_', ' ').capitalize()} board"
    return ((HERE / "page.html").read_text()
            .replace("%TITLE%", html.escape(title))
            .replace("%FONTS%", fonts)
            .replace("%LAYOUT%", LAYOUT_JS.strip())
            .replace("%DATA%", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))


def problems(walks: Dict[str, Dict]) -> List[str]:
    return [f"{key} ({locale}): {problem}" for locale, walk in walks.items()
            for key, screen in walk["screens"].items() for problem in screen["problems"]]
