"""Message / modal payloads -> HTML with the structure of Discord's own client."""

from __future__ import annotations

import html
from typing import Any, Callable, Dict, List, Optional

from .assets import AVATAR_URL, data_uri
from .context import RenderContext
from .icons import CHANNEL_ICONS, icon
from .markdown import Markdown, emoji_html
from .payload import Rendered

esc = html.escape
Payload = Dict[str, Any]

_BUTTON_STYLES = {1: "primary", 2: "secondary", 3: "success", 4: "danger", 5: "secondary", 6: "primary"}


def _css_colour(value: int) -> str:
    return f"#{value & 0xFFFFFF:06x}"


def _cid(*nodes: Payload) -> str:
    """The custom_ids behind a control, for a page that makes it clickable
    (``devtools.board``). They change nothing in the picture."""
    ids = " ".join(str(n["custom_id"]) for n in nodes if n.get("custom_id"))
    return f' data-cid="{esc(ids)}"' if ids else ""


class Renderer:
    """Draws messages and modals one after the other."""

    def __init__(self, ctx: RenderContext) -> None:
        self.ctx = ctx
        self.md = Markdown(ctx)
        self.files: Dict[str, bytes] = {}  # attachments of the current message
        self.openable = 0  # selects and "…" menus drawn so far
        self._components: Dict[int, Callable[[Payload], str]] = {
            1: self._action_row, 2: self._button, 3: self._string_select, 4: self._text_input,
            5: self._auto_select, 6: self._auto_select, 7: self._auto_select, 8: self._auto_select,
            9: self._section, 10: self._text_display, 11: self._thumbnail, 12: self._gallery,
            13: self._file, 14: self._separator, 17: self._container, 18: self._label,
            19: self._file_upload, 21: self._radio_group, 22: self._checkbox_group,
            23: self._checkbox, 24: self._collapsible, 25: self._overflow_menu, 28: self._color_picker,
        }
        self._in_container = False
        self._in_modal = False

    # -- entry points --------------------------------------------------------

    def draw(self, message: Rendered) -> str:
        self.files = message.files
        self._in_modal = message.is_modal
        return self.modal(message.data) if message.is_modal else self.message(message.data)

    def message(self, data: Payload) -> str:
        ctx = self.ctx
        parts: List[str] = []
        if data.get("content"):
            parts.append(f'<div class="content markup">{self.md.render(data["content"], jumbo=True)}</div>')
        accessories: List[str] = []
        components = data.get("components") or []
        is_v2 = any(c.get("type") not in (1,) for c in components)
        accessories += [self._embed(group) for group in _group_embeds(data.get("embeds") or [])]
        if not is_v2:  # a V2 message only shows the files its components reference
            accessories += [self._attachment(name) for name in self.files
                            if f"attachment://{name}" not in repr(data)]
        if components:
            cls = "accessories v2" if is_v2 else "accessories"
            accessories.append(f'<div class="{cls}">{self.components(components)}</div>')
        body = "".join(parts) + (f'<div class="accessories">{"".join(accessories)}</div>'
                                 if accessories else "")
        command = ""
        if ctx.command:
            command = (
                '<div class="reply"><span class="spine"></span>'
                f'<span class="mini-avatar">{esc(ctx.user_name[:1].upper())}</span>'
                f'<span class="reply-user">{esc(ctx.user_name)}</span>&nbsp;{ctx.text("used")}&nbsp;'
                f'<span class="reply-command">{esc("/" + ctx.command.lstrip("/"))}</span></div>')
        notice = ""
        if ctx.ephemeral:
            notice = (f'<div class="ephemeral-notice">{icon("eye", "", 16)} {ctx.text("ephemeral")} • '
                      f'<a>{ctx.text("dismiss")}</a></div>')
        return (
            f'<div class="message{" ephemeral" if ctx.ephemeral else ""}">{command}'
            f'<div class="row"><div class="avatar">{self._avatar()}</div>'
            f'<div class="header"><span class="username">{esc(ctx.app_name)}</span>'
            f'<span class="app-tag">{icon("check", "verified")}<span>APP</span></span>'
            f'<span class="clock">{ctx.text("clock")}</span></div>{body}{notice}</div></div>')

    def modal(self, data: Payload) -> str:
        ctx = self.ctx
        warning = esc(ctx.text("form")).format(app=f"<strong>{esc(ctx.app_name)}</strong>")
        return (
            '<div class="backdrop"><div class="modal"><div class="modal-header">'
            f'<div class="modal-logo">{self._avatar()}</div><h1>{esc(data.get("title") or "")}</h1>'
            f'<span class="modal-close">{icon("close", "", 20)}</span></div>'
            f'<div class="modal-body"><div class="modal-warning">{icon("warning", "", 16)}<span>{warning}</span></div>'
            f'<div class="modal-fields">{self.components(data.get("components") or [])}</div></div>'
            f'<div class="modal-footer"><span class="modal-button secondary">{ctx.text("cancel")}</span>'
            f'<span class="modal-button primary">{ctx.text("submit")}</span></div></div></div>')

    def _avatar(self) -> str:
        source = self.ctx.assets.image(AVATAR_URL)
        return f'<img src="{source}">' if source else '<span class="no-avatar">M</span>'

    def components(self, items: List[Payload]) -> str:
        return "".join(self.component(c) for c in items)

    def component(self, c: Payload) -> str:
        renderer = self._components.get(c.get("type"))
        if renderer is None:
            self.ctx.assets.warn(f"component type {c.get('type')} is not supported by the preview")
            return f'<div class="unsupported">Unsupported component type {esc(str(c.get("type")))}</div>'
        return renderer(c)

    def _next_open(self) -> bool:
        """Count one more openable control; is it the one ``--open`` asks for?"""
        self.openable += 1
        return self.openable == self.ctx.open_index

    # -- layout ----------------------------------------------------------------

    def _action_row(self, c: Payload) -> str:
        if self._in_modal:
            return self.components(c.get("components") or [])
        return f'<div class="action-row">{self.components(c.get("components") or [])}</div>'

    def _container(self, c: Payload) -> str:
        self._in_container = True
        inner = self.components(c.get("components") or [])
        self._in_container = False
        accent = c.get("accent_color")
        attrs = f' class="container accent" style="--accent:{_css_colour(accent)}"' \
            if accent is not None else ' class="container"'
        return self._spoiler(f"<div{attrs}>{inner}</div>", c.get("spoiler"))

    def _spoiler(self, inner: str, spoiler: Any, cls: str = "") -> str:
        if not spoiler or self.ctx.reveal_spoilers:
            return inner
        return (f'<div class="obscured {cls}"><div class="blurred">{inner}</div>'
                f'<span class="spoiler-label">{self.ctx.text("spoiler")}</span></div>')

    def _section(self, c: Payload) -> str:
        accessory = c.get("accessory") or {}
        # The browser finishes the layout (see LAYOUT_JS): like the client, a
        # control is centred next to a short text, and text wraps around otherwise.
        kind = "control" if accessory.get("type") in (2, 25) else "media"
        text = self.components(c.get("components") or [])
        side = self.component(accessory) if accessory else ""
        return ('<div class="section"><div class="section-children wrap" data-kind="'
                f'{kind}"><div class="accessory-space"></div><div class="section-text">{text}</div>'
                f'<div class="accessory">{side}</div><div class="sizer"></div></div></div>')

    def _text_display(self, c: Payload) -> str:
        reduced = " reduced" if self._in_container else ""
        return f'<div class="markup text-display{reduced}">{self.md.render(c.get("content") or "")}</div>'

    @staticmethod
    def _separator(c: Payload) -> str:
        cls = " divider" if c.get("divider", True) else ""
        return f'<div class="separator{cls}{" large" if c.get("spacing") == 2 else ""}"></div>'

    def _collapsible(self, c: Payload) -> str:
        items = []
        for item in c.get("items") or []:
            opened = self.ctx.expand or item.get("expanded")
            description = f'<div class="fold-description">{esc(item["description"])}</div>' \
                if item.get("description") else ""
            panel = f'<div class="fold-panel">{self.components(item.get("components") or [])}</div>' \
                if opened else ""
            items.append(
                f'<div class="fold-item"><div class="fold-trigger"><div class="fold-text">'
                f'<div class="fold-label">{esc(item.get("label") or "")}</div>{description}</div>'
                f'{icon("chevron-large", "" if opened else "folded", 20)}</div>{panel}</div>')
        place = "inside" if self._in_container else "standalone"
        return f'<div class="fold {place}">{"".join(items)}</div>'

    # -- media -------------------------------------------------------------------

    def _media(self, url: str) -> Optional[str]:
        """A data URI for a media URL (``attachment://`` included)."""
        if url.startswith("data:"):
            return url
        if url.startswith("attachment://"):
            data = self.files.get(url[len("attachment://"):])
            if data is None:
                self.ctx.assets.warn(f"no file given for {url}")
                return None
            return data_uri(data)
        return self.ctx.assets.image(url)

    def _img(self, url: str, cls: str = "") -> str:
        source = self._media(url)
        if source is None or not source.startswith("data:image/"):
            return f'<div class="no-image {cls}"><span>{esc(url.rsplit("/", 1)[-1][:40])}</span></div>'
        return f'<img class="{cls}" src="{source}">'

    def _thumbnail(self, c: Payload) -> str:
        image = f'<div class="thumbnail">{self._img((c.get("media") or {}).get("url") or "")}</div>'
        return self._spoiler(image, c.get("spoiler"), "small")

    def _gallery(self, c: Payload) -> str:
        cells = [self._spoiler(f'<div class="cell">{self._img((i.get("media") or {}).get("url") or "")}</div>',
                               i.get("spoiler"), "fill") for i in c.get("items") or []]
        return _mosaic(cells)

    def _file(self, c: Payload) -> str:
        url = (c.get("file") or {}).get("url") or ""
        return self._spoiler(self._file_card(url.rsplit("/", 1)[-1]), c.get("spoiler"))

    def _attachment(self, name: str) -> str:
        source = self._media(f"attachment://{name}")
        if source and source.startswith("data:image/"):
            return _mosaic([f'<div class="cell"><img src="{source}"></div>'])
        return self._file_card(name)

    def _file_card(self, name: str) -> str:
        data = self.files.get(name)
        size = f'<div class="file-size">{_size(len(data))}</div>' if data is not None else ""
        return (f'<div class="file">{icon("file", "file-icon")}<div class="file-text">'
                f'<div class="file-name">{esc(name)}</div>{size}</div></div>')

    # -- buttons, menus -------------------------------------------------------

    def _emoji(self, emoji: Optional[Payload], cls: str = "") -> str:
        if not emoji:
            return ""
        return emoji_html(self.ctx, emoji.get("name") or "", emoji.get("id"), cls=cls)

    def _button(self, c: Payload) -> str:
        style = c.get("style", 2)
        label = c.get("label") or ("Premium" if style == 6 else "")
        emoji = self._emoji(c.get("emoji"), "with-label" if label else "")
        launch = icon("launch", "launch", 16) if style == 5 else ""
        text = f'<span class="button-label">{esc(label)}</span>' if label else ""
        disabled = " disabled" if c.get("disabled") else ""
        return (f'<span class="button {_BUTTON_STYLES.get(style, "secondary")}{disabled}"{_cid(c)}>'
                f'<span class="button-content">{emoji}{text}{launch}</span></span>')

    def _overflow_menu(self, c: Payload) -> str:
        opened = self._next_open()
        popout = ""
        if opened:
            groups = []
            for group in c.get("groups") or []:
                label = f'<div class="menu-group">{esc(group["label"])}</div>' if group.get("label") else ""
                groups.append(label + "".join(self._menu_item(a) for a in group.get("components") or []))
            popout = f'<div class="popout menu">{"<hr>".join(groups)}</div>'
        actions = [a for group in c.get("groups") or [] for a in group.get("components") or []]
        return f'<span class="openable"{_cid(*actions)}><span class="more">{icon("more", "", 18)}</span>{popout}</span>'

    def _menu_item(self, c: Payload) -> str:
        cls = "".join((" danger" if c.get("style") == 2 else "", " disabled" if c.get("disabled") else ""))
        subtext = f'<div class="menu-subtext">{esc(c["description"])}</div>' if c.get("description") else ""
        link = icon("external", "menu-link", 16) if c.get("style") == 3 else ""
        return (f'<div class="menu-item{cls}">{self._emoji(c.get("emoji"))}'
                f'<div class="menu-label">{esc(c.get("label") or "")}{subtext}</div>{link}</div>')

    # -- selects -----------------------------------------------------------------

    def _select(self, c: Payload, value: str, options: Callable[[], str]) -> str:
        popout = f'<div class="popout options">{options()}</div>' if self._next_open() else ""
        cls = "".join((" disabled" if c.get("disabled") else "", " in-modal" if self._in_modal else ""))
        if not value:
            value = (f'<span class="placeholder">'
                     f'{esc(c.get("placeholder") or self.ctx.text("select"))}</span>')
        return (f'<div class="openable select-wrap{cls}"{_cid(c)}><div class="select">{value}'
                f'{icon("chevron-small", "chevron", 20)}</div>{popout}</div>')

    def _string_select(self, c: Payload) -> str:
        options = c.get("options") or []
        chosen = [o for o in options if o.get("default")]
        multiple = (c.get("max_values") or 1) > 1
        value = ""
        if chosen and multiple:
            value = '<span class="tags">' + "".join(
                f'<span class="tag">{self._emoji(o.get("emoji"), "tag-emoji")}<span>{esc(o["label"])}</span></span>'
                for o in chosen) + "</span>"
        elif chosen:
            value = (f'<span class="value">{self._emoji(chosen[0].get("emoji"), "with-label")}'
                     f'<span>{esc(chosen[0]["label"])}</span></span>')

        def rows() -> str:
            offset = any(o.get("emoji") for o in options)
            out = []
            for o in options:
                description = f'<span class="option-description">{esc(o["description"])}</span>' \
                    if o.get("description") else ""
                shift = " offset" if offset and not o.get("emoji") else ""
                mark = f'<i class="tick{" on" if o in chosen else ""}">{icon("check", "", 14)}</i>' \
                    if multiple else ""
                out.append(f'<div class="option{" selected" if o in chosen and not multiple else ""}">'
                           f'{self._emoji(o.get("emoji"), "with-label")}<div class="option-text{shift}">'
                           f'<strong>{esc(o["label"])}</strong>{description}</div>{mark}</div>')
            return "".join(out)

        return self._select(c, value, rows)

    def _auto_select(self, c: Payload) -> str:
        """User (5), role (6), mentionable (7) and channel (8) selects."""
        kinds = {5: "user", 6: "role", 8: "channel"}
        chosen = [(d.get("type") or kinds.get(c["type"], "user"), str(d["id"]))
                  for d in c.get("default_values") or []]
        value = ""
        if chosen and (c.get("max_values") or 1) > 1:
            value = '<span class="tags">' + "".join(
                f'<span class="pill">{self._entity(kind, i, 16)}{icon("close", "pill-close", 16)}</span>'
                for kind, i in chosen) + "</span>"
        elif chosen:
            value = f'<span class="value">{self._entity(*chosen[0], 16)}</span>{icon("close", "clear", 16)}'

        def rows() -> str:
            names = self.ctx.names
            known = {"user": names.users, "role": names.roles, "channel": names.channels}
            wanted = ("user", "role") if c["type"] == 7 else (kinds[c["type"]],)
            entries = [(kind, i) for kind in wanted for i in known[kind]] or [(kind, "0") for kind in wanted]
            return "".join(f'<div class="option entity">{self._entity(kind, i, 24)}</div>'
                           for kind, i in entries[:25])

        return self._select(c, value, rows)

    def _entity(self, kind: str, entity_id: str, size: int) -> str:
        names, locale = self.ctx.names, self.ctx.locale
        if kind == "channel":
            name, channel_type = names.channel(entity_id, locale)
            picture = icon(CHANNEL_ICONS.get(channel_type, "text"), "", size)
        elif kind == "role":
            name, colour = names.role(entity_id, locale)
            tint = _css_colour(colour) if colour else "#99aab5"
            picture = f'<span style="color:{tint};display:flex">{icon("role", "", size)}</span>'
        else:
            name = names.user(entity_id, locale)
            picture = (f'<span class="mini-avatar" style="--size:{size}px">{esc(name[:1].upper())}</span>')
        return f'<span class="entity-picture">{picture}</span><span class="entity-name">{esc(name)}</span>'

    # -- modal inputs ------------------------------------------------------------

    def _label(self, c: Payload) -> str:
        child = c.get("component") or {}
        if child.get("type") == 23:
            return self._checkbox({**child, "label": c.get("label"), "description": c.get("description")})
        # Discord marks a field as required unless the payload says otherwise.
        star = '<span class="required">*</span>' if child.get("required", child.get("type") != 23) else ""
        description = f'<div class="field-description">{esc(c["description"])}</div>' \
            if c.get("description") else ""
        return (f'<div class="field"><div class="field-label">{esc(c.get("label") or "")}{star}</div>'
                f"{description}{self.component(child)}</div>")

    def _text_input(self, c: Payload) -> str:
        value = c.get("value")
        shown = esc(value) if value else f'<span class="placeholder">{esc(c.get("placeholder") or "")}</span>'
        counter = ""
        paragraph = c.get("style") == 2
        if paragraph and c.get("max_length"):
            counter = f'<span class="counter">{len(value or "")}/{c["max_length"]}</span>'
        box = f'<div class="input{" paragraph" if paragraph else ""}"><div>{shown}</div>{counter}</div>'
        if c.get("label"):  # the older form: a text input carrying its own label
            star = '<span class="required">*</span>' if c.get("required", True) else ""
            return f'<div class="field"><div class="field-label">{esc(c["label"])}{star}</div>{box}</div>'
        return box

    def _color_picker(self, c: Payload) -> str:
        default = c.get("default")
        if default is None:
            swatch, label, cls = '<span class="swatch empty"></span>', self.ctx.text("color"), " placeholder"
        else:
            shown = _css_colour(default)
            swatch, label, cls = f'<span class="swatch" style="background:{shown}"></span>', shown.upper(), ""
        clear = icon("close", "clear", 16) if default is not None and not c.get("required", True) else ""
        return (f'<div class="input color">{swatch}<span class="color-value{cls}">{esc(label)}</span>'
                f'{clear}{icon("chevron-small", "chevron", 20)}</div>')

    def _file_upload(self, c: Payload) -> str:
        count = c.get("max_values") or 1
        browse = f'<a>{self.ctx.text("browse")}</a>'
        drop = self.ctx.text("drop_many" if count > 1 else "drop_one").format(browse=browse)
        hint = self.ctx.text("upto").format(count=count) if count > 1 else self.ctx.text("single")
        return (f'<div class="upload">{icon("file-up", "", 20)}<div>{drop}</div>'
                f'<div class="upload-hint">{hint}</div></div>')

    def _choice(self, option: Payload, shape: str) -> str:
        on = " on" if option.get("default") else ""
        mark = icon("check", "", 14) if shape == "box" else "<b></b>"
        description = f'<div class="choice-description">{esc(option["description"])}</div>' \
            if option.get("description") else ""
        return (f'<div class="choice"><i class="{shape}{on}">{mark}</i><div>'
                f'<div class="choice-label">{esc(option.get("label") or "")}</div>{description}</div></div>')

    def _radio_group(self, c: Payload) -> str:
        options = c.get("options") or []
        clear = ""
        if not c.get("required", True) and any(o.get("default") for o in options):
            clear = f'<div class="choice-clear"><span class="button secondary">{self.ctx.text("clear")}</span></div>'
        return f'<div class="choices">{"".join(self._choice(o, "dot") for o in options)}{clear}</div>'

    def _checkbox_group(self, c: Payload) -> str:
        return f'<div class="choices">{"".join(self._choice(o, "box") for o in c.get("options") or [])}</div>'

    def _checkbox(self, c: Payload) -> str:
        return self._choice(c, "box")

    # -- embeds --------------------------------------------------------------------

    def _embed(self, group: List[Payload]) -> str:
        e = group[0]
        md = self.md
        rows: List[str] = []
        if (e.get("provider") or {}).get("name"):
            rows.append(f'<div class="embed-provider">{esc(e["provider"]["name"])}</div>')
        author = e.get("author") or {}
        if author.get("name"):
            picture = self._img(author["icon_url"], "embed-author-icon") if author.get("icon_url") else ""
            rows.append(f'<div class="embed-author">{picture}<span>{esc(author["name"])}</span></div>')
        if e.get("title"):
            title = md.inline(e["title"])
            rows.append(f'<div class="embed-title markup">{f"<a>{title}</a>" if e.get("url") else title}</div>')
        if e.get("description"):
            rows.append(f'<div class="embed-description markup">{md.render(e["description"])}</div>')
        if e.get("fields"):
            rows.append(f'<div class="embed-fields">{self._embed_fields(e["fields"])}</div>')
        images = [g["image"]["url"] for g in group if (g.get("image") or {}).get("url")]
        if len(images) == 1:
            rows.append(f'<div class="embed-image">{self._img(images[0])}</div>')
        elif images:
            cells = [f'<div class="cell">{self._img(url)}</div>' for url in images[:4]]
            rows.append(f'<div class="embed-image many">{_mosaic(cells)}</div>')
        thumbnail = (e.get("thumbnail") or {}).get("url")
        if thumbnail:
            rows.append(f'<div class="embed-thumbnail">{self._img(thumbnail)}</div>')
        footer = e.get("footer") or {}
        stamp = _embed_clock(e.get("timestamp"), self.ctx) if e.get("timestamp") else ""
        if footer.get("text") or stamp:
            picture = self._img(footer["icon_url"], "embed-footer-icon") if footer.get("icon_url") else ""
            text = '<span class="embed-dot">•</span>'.join(
                x for x in (esc(footer.get("text") or ""), esc(stamp)) if x)
            rows.append(f'<div class="embed-footer">{picture}<span>{text}</span></div>')
        # 0 is a real colour in the API but the client draws it as "no colour".
        colour = f' style="border-left-color:{_css_colour(e["color"])}"' if e.get("color") else ""
        return (f'<article class="embed"{colour}><div class="embed-grid'
                f'{" with-thumbnail" if thumbnail else ""}">{"".join(rows)}</div></article>')

    def _embed_fields(self, fields: List[Payload]) -> str:
        out: List[str] = []
        line: List[Payload] = []

        def one(field: Payload, column: str) -> None:
            out.append(f'<div class="embed-field" style="grid-column:{column}">'
                       f'<div class="embed-field-name markup">{self.md.inline(field.get("name") or "")}</div>'
                       f'<div class="embed-field-value markup">{self.md.render(field.get("value") or "")}</div></div>')

        def flush() -> None:
            width = 12 // max(len(line), 1)
            for index, field in enumerate(line):
                one(field, f"{index * width + 1}/{(index + 1) * width + 1}")
            line.clear()

        for field in fields:
            if field.get("inline"):
                line.append(field)
                if len(line) == 3:
                    flush()
            else:
                flush()
                one(field, "1/13")
        flush()
        return "".join(out)


def _group_embeds(embeds: List[Payload]) -> List[List[Payload]]:
    """Embeds sharing one URL are merged by the client into a gallery."""
    groups: List[List[Payload]] = []
    for embed in embeds:
        if groups and embed.get("url") and groups[-1][0].get("url") == embed["url"] and embed.get("image"):
            groups[-1].append(embed)
        else:
            groups.append([embed])
    return groups


def _embed_clock(raw: str, ctx: RenderContext) -> str:
    from datetime import datetime, timezone
    from .markdown import format_timestamp
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return format_timestamp(int(when.timestamp()), "s", ctx.locale, ctx.now)


def _size(count: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if count < 1024 or unit == "MB":
            return f"{count} {unit}" if unit == "bytes" else f"{count:.2f} {unit}"
        count /= 1024
    return ""


def _mosaic(cells: List[str]) -> str:
    """Discord's media layout for 1-10 pictures."""
    count = len(cells)
    if count == 0:
        return ""
    if count == 1:
        return f'<div class="gallery single">{cells[0]}</div>'
    if count == 2:
        return f'<div class="gallery"><div class="two">{"".join(cells)}</div></div>'
    if count == 3:
        return (f'<div class="gallery"><div class="three"><div class="main">{cells[0]}</div>'
                f'<div class="side">{cells[1]}{cells[2]}</div></div></div>')
    if count == 4:
        return f'<div class="gallery"><div class="four">{"".join(cells)}</div></div>'
    first = count % 3
    top = f'<div class="{"wide" if first == 1 else "two"}">{"".join(cells[:first])}</div>' if first else ""
    return f'<div class="gallery">{top}<div class="grid">{"".join(cells[first:])}</div></div>'
