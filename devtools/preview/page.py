"""Payloads -> page -> PNG."""

from __future__ import annotations

import copy
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .assets import AVATAR_URL, Assets
from .components import Renderer
from .context import Names, RenderContext
from .markdown import remote_emojis
from .payload import Rendered, to_messages, walk

HERE = Path(__file__).parent
THEMES: Dict[str, Dict[str, str]] = json.loads((HERE / "themes.json").read_text())
#: "dark" and "light" are the two everybody has; ash / onyx are the other two dark ones.
DEFAULT_THEMES = ("dark", "light")
DEFAULT_WIDTH = 760

#: Set by Claude Code's cloud containers; elsewhere Playwright finds its own browser.
_CONTAINER_CHROMIUM = "/opt/pw-browsers/chromium"

# What the client computes in JavaScript:
# - a section centres a control next to a short text, and otherwise lets the
#   text wrap around the accessory;
# - popouts live in their own layer, above everything.
LAYOUT_JS = """
async (root) => {
  root ||= document;
  await document.fonts.ready;
  const LIMIT = 440;
  for (const children of root.querySelectorAll('.section-children')) {
    const accessory = children.querySelector(':scope > .accessory');
    const text = children.querySelector(':scope > .section-text');
    if (!accessory.children.length) { children.classList.remove('wrap'); continue; }
    const control = children.dataset.kind === 'control';
    const probe = text.cloneNode(true);
    probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content';
    children.append(probe);
    const natural = Math.ceil(probe.getBoundingClientRect().width);
    probe.remove();
    const sizer = children.querySelector(':scope > .sizer');
    const box = () => accessory.getBoundingClientRect();
    sizer.style.width = Math.ceil(natural + 12 + box().width) + 'px';
    if (children.getBoundingClientRect().width < LIMIT && box().width > 200)
      accessory.classList.add('limited');
    if (control) {
      children.classList.remove('wrap');
      children.classList.add('line');
      if (text.getBoundingClientRect().height <= box().height) continue;
      children.classList.remove('line');
      children.classList.add('wrap');
    }
    const space = children.querySelector(':scope > .accessory-space');
    space.style.width = box().width + 'px';
    space.style.height = box().height + 'px';
    children.classList.toggle('below', text.getBoundingClientRect().height > box().height);
    children.style.minHeight = box().height + 'px';
  }
  const stage = root.getElementById('stage');
  for (const popout of root.querySelectorAll('.popout')) {
    const anchor = popout.parentElement.getBoundingClientRect();
    if (popout.classList.contains('options')) popout.style.width = anchor.width + 'px';
    popout.style.right = 'auto';
    stage.append(popout);
    const width = popout.getBoundingClientRect().width;
    const top = stage.getBoundingClientRect().top;
    popout.style.left = Math.max(8, Math.min(anchor.left, stage.clientWidth - width - 16)) + 'px';
    popout.style.top = (anchor.bottom - top) + 'px';
    const bottom = popout.getBoundingClientRect().bottom - top;
    if (bottom + 16 > stage.offsetHeight) stage.style.height = (bottom + 16) + 'px';
  }
  await Promise.all([...root.querySelectorAll('img')].map(i => i.decode().catch(() => {})));
}
"""


def build_html(messages: Sequence[Rendered], theme: str, ctx: RenderContext, *, width: int) -> str:
    """The complete, self-contained page for one theme."""
    variables = "".join(f"--{name}:{value};" for name, value in THEMES[theme].items())
    renderer = Renderer(ctx)  # one for the page: --open counts across messages
    body = "".join(renderer.draw(m) for m in messages)
    if ctx.open_index and ctx.open_index > renderer.openable:
        ctx.assets.warn(f"--open {ctx.open_index}: only {renderer.openable} menu(s) to open")
    css = (HERE / "style.css").read_text()
    return (
        f'<!doctype html><html lang="{ctx.locale}"><head><meta charset="utf-8">'
        f"<style>{ctx.assets.font_css()}</style><style>:root{{{variables}--width:{width}px}}{css}</style></head>"
        f'<body class="theme-{"light" if theme == "light" else "dark"}">'
        f'<div id="stage" style="position:relative">{body}</div></body></html>')


def themed(messages: Iterable[Rendered], theme: str, icons: str) -> List[Rendered]:
    """Swap the white icons for their ``_dark`` twins, like the bot does for a
    user who chose the light theme (``utils/icon_theme.py``)."""
    if icons == "white" or (icons == "auto" and theme != "light"):
        return list(messages)
    from utils.icon_theme import swap_payload
    out = []
    for message in messages:
        data = copy.deepcopy(message.data)
        out.append(Rendered(swap_payload(data) or data, message.files))
    return out


def prefetch(assets: Assets, messages: Iterable[Rendered]) -> None:
    urls: List[str] = [AVATAR_URL]
    for message in messages:
        for node in walk(message.data):
            emoji = node.get("emoji")
            if isinstance(emoji, dict):
                if emoji.get("id"):
                    urls.append(Assets.emoji_url(str(emoji["id"])))
                elif emoji.get("name"):
                    urls.append(Assets.twemoji_url(emoji["name"]))
            for key, value in node.items():
                if isinstance(value, str):
                    if key in ("content", "description", "value", "name", "title"):
                        urls += remote_emojis(value)
                    if key in ("url", "icon_url") and value.startswith("http") and \
                            node.get("type") != 2 and "style" not in node and "description" not in node:
                        urls.append(value)
    assets.prefetch(urls)


def _screenshot(pages: Dict[Path, str], width: int, scale: float) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("Playwright is missing. Run: pip install -r requirements-dev.txt "
                         "&& python -m playwright install chromium") from None
    options: Dict[str, Any] = {}
    executable = os.environ.get("PREVIEW_CHROMIUM") or (
        _CONTAINER_CHROMIUM if os.path.exists(_CONTAINER_CHROMIUM) else None)
    if executable:
        options["executable_path"] = executable
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(**options)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                raise SystemExit("Chromium is missing. Run: python -m playwright install chromium") from None
            raise
        context = browser.new_context(viewport={"width": width, "height": 800}, device_scale_factor=scale)
        for path, html in pages.items():
            page = context.new_page()
            page.set_content(html, wait_until="load")
            page.evaluate(LAYOUT_JS)
            page.locator("#stage").screenshot(path=str(path))
            page.close()
        browser.close()


def render(
    value: Any,
    output: "str | Path",
    *,
    themes: Sequence[str] = DEFAULT_THEMES,
    locale: str = "en-US",
    width: int = DEFAULT_WIDTH,
    scale: float = 2,
    icons: str = "auto",
    names: Optional[Names] = None,
    command: Optional[str] = None,
    user_name: str = "Jules",
    app_name: str = "Moddy",
    ephemeral: bool = False,
    reveal_spoilers: bool = False,
    expand: bool = False,
    open_index: Optional[int] = None,
    offline: bool = False,
    assets: Optional[Assets] = None,
) -> List[Path]:
    """Draw ``value`` and write ``<output>.<theme>.png`` for each theme.

    ``value`` is a view, a modal, an embed (or a list of embeds), a text, a dict
    of ``send()`` arguments, or a list of those (several messages). Problems
    that do not prevent drawing (unknown emoji, missing image) go to stderr.
    """
    unknown = [t for t in themes if t not in THEMES]
    if unknown:
        raise ValueError(f"unknown theme {unknown[0]!r}, expected one of {', '.join(THEMES)}")
    messages = to_messages(value)
    if all(m.is_modal for m in messages):
        width = min(width, 528)
    assets = assets or Assets(offline=offline)
    ctx = RenderContext(
        assets=assets, names=names or Names(), locale=locale, app_name=app_name, command=command,
        user_name=user_name, ephemeral=ephemeral, reveal_spoilers=reveal_spoilers, expand=expand,
        open_index=open_index)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    versions = {theme: themed(messages, theme, icons) for theme in themes}
    try:
        prefetch(assets, [m for version in versions.values() for m in version])
        pages = {
            output.with_name(f"{output.name}.{theme}.png"): build_html(version, theme, ctx, width=width)
            for theme, version in versions.items()}
    finally:
        assets.close()
    # Playwright's sync API refuses to run inside an event loop: use a thread.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_screenshot, pages, width, scale).result()
    for warning in assets.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return list(pages)
