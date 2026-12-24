"""What a staff member may put on their moddy.app/team page.

Pure validation and image preparation. The backend reads the stored values and
serves them publicly, so nothing unvalidated may get past this module.
See docs/features/TEAM_PAGE.md.
"""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from core.tools.media_errors import MediaError

MAX_NAME_LENGTH = 40
MAX_BIO_LENGTH = 600
MAX_LINKS = 5
MAX_LINK_LABEL = 30
MAX_URL_LENGTH = 200
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
BANNER_WIDTH, BANNER_HEIGHT = 1500, 600

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}[a-z0-9_]")
# Paths of the website itself under /team/.
RESERVED_SLUGS = frozenset({"member", "index"})


def normalize_slug(value: str) -> Optional[str]:
    """A custom page address, or ``None`` when it cannot be one."""
    slug = (value or "").strip().lower()
    if not _SLUG.fullmatch(slug) or slug in RESERVED_SLUGS:
        return None
    return slug


@dataclass(frozen=True)
class Links:
    links: List[Dict[str, str]]
    rejected: List[str]
    too_many: bool


def _https_url(value: str) -> Optional[str]:
    if len(value) > MAX_URL_LENGTH or any(c.isspace() for c in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    # No user@host: it makes a link look like it goes somewhere else.
    if parts.scheme != "https" or "." not in (parts.hostname or "") or "@" in parts.netloc:
        return None
    return value


def parse_links(text: str) -> Links:
    """One link per line: ``Name | https://…`` or the address alone."""
    links: List[Dict[str, str]] = []
    rejected: List[str] = []
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    for line in lines[:MAX_LINKS]:
        label, _, url = line.rpartition("|")
        url = _https_url(url.strip())
        if url is None:
            rejected.append(line)
            continue
        label = label.strip() or urlsplit(url).hostname.removeprefix("www.")
        links.append({"label": label[:MAX_LINK_LABEL], "url": url})
    return Links(links=links, rejected=rejected, too_many=len(lines) > MAX_LINKS)


def format_links(links: List[Dict[str, str]]) -> str:
    """The stored links, back as the lines that are typed."""
    return "\n".join(f"{link['label']} | {link['url']}" for link in links)


@dataclass(frozen=True)
class Banner:
    data: bytes
    sha256: str


def prepare_banner(raw: bytes) -> Banner:
    """Crop an uploaded picture to the banner and re-encode it (no metadata).

    Raises :class:`MediaError`. CPU-bound: run it with ``asyncio.to_thread``.
    """
    from PIL import Image, ImageOps
    from core.tools.image_ops import load_frames

    if not raw:
        raise MediaError("unreadable")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise MediaError("too_large")
    try:
        frame = load_frames(raw, animated_ok=False)[0][0]
        if frame.mode == "RGBA":
            base = Image.new("RGB", frame.size, (255, 255, 255))
            base.paste(frame, mask=frame.getchannel("A"))
            frame = base
        fitted = ImageOps.fit(frame.convert("RGB"), (BANNER_WIDTH, BANNER_HEIGHT), Image.LANCZOS)
        out = io.BytesIO()
        fitted.save(out, format="JPEG", quality=85, optimize=True, progressive=True)
    except MediaError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises a zoo of types
        raise MediaError("unreadable") from exc
    data = out.getvalue()
    return Banner(data=data, sha256=hashlib.sha256(data).hexdigest())
