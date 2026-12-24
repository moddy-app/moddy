"""Remote files the preview needs, downloaded once and cached on disk.

* **gg sans / gg mono**, Discord's own fonts. They are proprietary: they are
  fetched from Discord's public web client into the git-ignored cache and must
  NEVER be committed. Without network, the preview falls back to the next font
  of Discord's own font stack (Noto Sans, then the system one).
* **Custom emojis** (Discord CDN) and **Unicode emojis** (Twemoji, the set
  Discord draws).
* Any image a message links to.

Everything is embedded in the page as a data URI, so the browser itself never
touches the network. A missing file is reported in ``warnings`` and drawn as a
visible placeholder: a wrong emoji id must be seen, not hidden.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / ".cache" / "discord-preview"

DISCORD = "https://discord.com"
APP_EMOJIS = Path(__file__).resolve().parents[2] / "assets" / "emojis"
EMOJI_URL = "https://cdn.discordapp.com/emojis/{id}.{ext}?size=96&quality=lossless"
TWEMOJI_URL = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets/svg/{code}.svg"
#: Moddy's avatar. After a change of logo, paste its new CDN link here.
AVATAR_URL = ("https://cdn.discordapp.com/avatars/1373916203814490194/"
              "a23f18080889d41e209792d92ce583e4.png?size=128")
_AGENT = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36"}

#: Families of Discord's stylesheet worth having, by weight / style.
_FONT_FAMILIES = ("gg sans", "gg mono")

_MIMES = (
    (b"\x89PNG", "image/png"), (b"GIF8", "image/gif"), (b"\xff\xd8", "image/jpeg"),
    (b"RIFF", "image/webp"), (b"wOF2", "font/woff2"),
)


def sniff(data: bytes) -> str:
    for magic, mime in _MIMES:
        if data.startswith(magic):
            return mime
    if b"<svg" in data[:600]:
        return "image/svg+xml"
    return "application/octet-stream"


def data_uri(data: bytes) -> str:
    return f"data:{sniff(data)};base64,{base64.b64encode(data).decode()}"


class Assets:
    """Cached downloads. ``offline=True`` only ever reads the cache."""

    def __init__(self, cache_dir: Path = CACHE_DIR, *, offline: bool = False) -> None:
        self.cache_dir = cache_dir
        self.offline = offline
        self.warnings: List[str] = []
        self._memory: Dict[str, Optional[bytes]] = {}
        self._client = None

    # -- downloads ---------------------------------------------------------

    def _http(self):
        if self._client is None:
            import httpx
            self._client = httpx.Client(timeout=15, follow_redirects=True, headers=_AGENT)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def fetch(self, url: str) -> Optional[bytes]:
        """The bytes behind ``url`` (memory, then disk, then network) or ``None``."""
        if url in self._memory:
            return self._memory[url]
        path = self.cache_dir / "files" / hashlib.sha256(url.encode()).hexdigest()
        data: Optional[bytes] = None
        if path.exists():
            data = path.read_bytes()
        elif not self.offline:
            try:
                response = self._http().get(url)
                if response.status_code == 200 and response.content:
                    data = response.content
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            except Exception as error:  # network down, bad URL…: draw a placeholder
                self.warn(f"download failed: {url} ({type(error).__name__})")
        self._memory[url] = data
        return data

    def prefetch(self, urls: Iterable[str]) -> None:
        todo = [u for u in dict.fromkeys(urls) if u not in self._memory]
        if not todo:
            return
        if not self.offline:
            self._http()
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(self.fetch, todo))

    # -- what the renderer asks for ----------------------------------------

    def image(self, url: str) -> Optional[str]:
        data = self.fetch(url)
        if data is None or not sniff(data).startswith("image/"):
            self.warn(f"image unavailable: {url}")
            return None
        return data_uri(data)

    @staticmethod
    def emoji_url(emoji_id: str) -> str:
        # A PNG exists for every emoji, animated ones included (first frame).
        return EMOJI_URL.format(id=emoji_id, ext="png")

    @staticmethod
    def app_emoji(name: str) -> Optional[bytes]:
        """An emoji Moddy uploads itself (``assets/emojis``), from its file."""
        found = sorted(APP_EMOJIS.glob(f"*/{name}.*"))
        return next((f.read_bytes() for f in found if f.suffix in (".png", ".gif")), None)

    def custom_emoji(self, name: str, emoji_id: str) -> Optional[str]:
        data = self.app_emoji(name) or self.fetch(self.emoji_url(emoji_id))
        if data is None:
            self.warn(f"emoji not found on Discord: <:{name}:{emoji_id}>")
            return None
        return data_uri(data)

    @staticmethod
    def twemoji_url(emoji: str) -> str:
        chars = emoji if "\u200d" in emoji else emoji.replace("\ufe0f", "")
        return TWEMOJI_URL.format(code="-".join(f"{ord(c):x}" for c in chars))

    def unicode_emoji(self, emoji: str) -> Optional[str]:
        data = self.fetch(self.twemoji_url(emoji))
        return data_uri(data) if data else None

    # -- fonts ---------------------------------------------------------------

    def font_css(self) -> str:
        """``@font-face`` rules for Discord's fonts, or ``""`` when unreachable."""
        index = self.cache_dir / "fonts.json"
        faces: List[Dict[str, str]] = []
        if index.exists():
            faces = json.loads(index.read_text())
        elif not self.offline:
            try:
                faces = self._discover_fonts()
            except Exception as error:
                self.warn(f"Discord fonts lookup failed ({type(error).__name__})")
            if faces:
                index.parent.mkdir(parents=True, exist_ok=True)
                index.write_text(json.dumps(faces, indent=1))
        self.prefetch(face["url"] for face in faces)
        rules = []
        for face in faces:
            data = self.fetch(face["url"])
            if data:
                rules.append(
                    f"@font-face{{font-family:'{face['family']}';font-weight:{face['weight']};"
                    f"font-style:{face['style']};src:url({data_uri(data)}) format('woff2')}}")
        if not rules:
            self.warn("Discord's fonts are unavailable: the text uses a fallback font, "
                      "so line breaks may differ from the real client")
        return "\n".join(rules)

    def _discover_fonts(self) -> List[Dict[str, str]]:
        http = self._http()
        page = http.get(f"{DISCORD}/app").text
        sheets = dict.fromkeys(re.findall(r'["\'](/assets/[\w.-]+\.css)["\']', page))

        def read(path: str) -> str:
            try:
                return http.get(DISCORD + path).text
            except Exception:
                return ""

        with ThreadPoolExecutor(max_workers=8) as pool:
            css = "\n".join(pool.map(read, sheets))
        return parse_font_faces(css)


def parse_font_faces(css: str) -> List[Dict[str, str]]:
    """The gg sans / gg mono ``@font-face`` entries of a stylesheet."""
    faces: Dict[tuple, Dict[str, str]] = {}
    for body in re.findall(r"@font-face\s*\{([^}]*)\}", css):
        family = re.search(r"font-family:\s*[\"']?([^;\"']+)", body)
        source = re.search(r"url\([\"']?(/assets/[^)\"']+\.woff2)", body)
        if not family or not source or family.group(1).strip() not in _FONT_FAMILIES:
            continue
        weight = re.search(r"font-weight:\s*(\w+)", body)
        style = re.search(r"font-style:\s*(\w+)", body)
        face = {
            "family": family.group(1).strip(),
            "weight": {"normal": "400", "bold": "700"}.get(
                weight.group(1), weight.group(1)) if weight else "400",
            "style": style.group(1) if style else "normal",
            "url": DISCORD + source.group(1),
        }
        faces.setdefault((face["family"], face["weight"], face["style"]), face)
    return list(faces.values())
