"""Draw a Moddy message exactly as Discord would, without Discord.

    python -m devtools.preview "utils.components_v2:create_error_message('Title', 'Text')"

A Components V2 view, an embed or a modal goes in, one PNG per theme comes out:
no token, no database, no running bot. See docs/guides/MESSAGE_PREVIEW.md.

From Python::

    from devtools.preview import render
    render(view, "previews/my_view", locale="fr")

Nothing here is imported by the bot; the dependencies (Playwright, Pygments,
httpx) are in ``requirements-dev.txt`` only.
"""

from .page import DEFAULT_THEMES, THEMES, render

__all__ = ["render", "THEMES", "DEFAULT_THEMES"]
