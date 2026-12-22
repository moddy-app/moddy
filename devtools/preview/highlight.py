"""Code block colouring: Pygments tokens mapped on Discord's code colours, + ANSI."""

from __future__ import annotations

import html
import re
from typing import Optional

_TOKEN_CLASSES = (
    ("Comment", "comment"), ("Keyword.Type", "type"), ("Keyword.Constant", "number"),
    ("Keyword", "keyword"), ("Literal.String.Regex", "regexp"), ("Literal.String.Escape", "escape"),
    ("Literal.String", "string"), ("Literal.Number", "number"), ("Name.Function", "title"),
    ("Name.Class", "title"), ("Name.Builtin", "builtin"), ("Name.Decorator", "decorator"),
    ("Name.Tag", "tag"), ("Name.Attribute", "attribute"), ("Operator", "operator"),
    ("Generic.Inserted", "addition"), ("Generic.Deleted", "deletion"), ("Generic.Heading", "section"),
)
_ANSI = re.compile(r"\x1b\[([\d;]*)m")


def highlight(code: str, language: Optional[str]) -> str:
    if not language:
        return html.escape(code)
    if language.lower() == "ansi":
        return _ansi(code)
    try:
        from pygments.lexers import get_lexer_by_name
        lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
    except Exception:  # unknown language (or no Pygments): Discord shows plain text too
        return html.escape(code)
    out = []
    for token, value in lexer.get_tokens(code):
        name = str(token).removeprefix("Token.")
        cls = next((c for prefix, c in _TOKEN_CLASSES if name.startswith(prefix)), None)
        text = html.escape(value)
        out.append(f'<span class="hl-{cls}">{text}</span>' if cls else text)
    return "".join(out)


def _ansi(code: str) -> str:
    out, styles, pos = [], {}, 0

    def emit(text: str) -> None:
        if text:
            css = ";".join(f"{k}:{v}" for k, v in styles.items())
            out.append(f'<span style="{css}">{html.escape(text)}</span>' if css else html.escape(text))

    names = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
    for match in _ANSI.finditer(code):
        emit(code[pos:match.start()])
        pos = match.end()
        for raw in (match.group(1) or "0").split(";"):
            value = int(raw or 0)
            if value == 0:
                styles.clear()
            elif value == 1:
                styles["font-weight"] = "700"
            elif value == 4:
                styles["text-decoration"] = "underline"
            elif 30 <= value <= 37:
                styles["color"] = f"var(--ansi-{names[value - 30]})"
            elif 40 <= value <= 47:
                styles["background"] = f"var(--ansi-{names[value - 40]})"
    emit(code[pos:])
    return "".join(out)
