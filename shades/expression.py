"""Server settings of a shade's expression (PLAN §10.1, §10.2, §11, §12, P2-14).

Three keys of ``guilds.data.modules.shades``:

- ``server_emojis``: ``{"favorites": [emoji_id...], "excluded": [emoji_id...]}``
  (ids as decimal text, at most 25 each);
- ``gifs``: ``{"frequency": "never" | "rare" | "sometimes", "banks": ["moddy", "guild"]}``
  (default ``rare``, both banks);
- ``jokes``: ``{"allow_dark": bool, "allow_adult": bool}`` (both off by
  default; adult jokes only ever in an NSFW channel, checked by the code).

Pure: :func:`settings_of` never raises (invalid → defaults, the most
restrictive reading), :func:`validate` is the strict check used by
``modules/shades.py::validate_config``. Imported on first use (RAM budget).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Tuple

MAX_EMOJI_IDS = 25
GIF_FREQUENCIES = ("never", "rare", "sometimes")
DEFAULT_GIF_FREQUENCY = "rare"
GIF_BANKS = ("moddy", "guild")


class ExpressionError(ValueError):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


@dataclass(frozen=True)
class EmojiSettings:
    favorites: Tuple[int, ...] = ()
    excluded: Tuple[int, ...] = ()


@dataclass(frozen=True)
class GifSettings:
    frequency: str = DEFAULT_GIF_FREQUENCY
    banks: Tuple[str, ...] = GIF_BANKS


@dataclass(frozen=True)
class JokeSettings:
    allow_dark: bool = False
    allow_adult: bool = False


@dataclass(frozen=True)
class Settings:
    emojis: EmojiSettings = field(default_factory=EmojiSettings)
    gifs: GifSettings = field(default_factory=GifSettings)
    jokes: JokeSettings = field(default_factory=JokeSettings)


def _extra(cfg: Any) -> Dict[str, Any]:
    if isinstance(cfg, dict):
        return cfg
    return getattr(cfg, "model_extra", None) or {}


def _ids(value: Any) -> Tuple[int, ...]:
    out = []
    for item in value if isinstance(value, list) else ():
        text = str(item)
        if text.isdigit() and 15 <= len(text) <= 22 and int(text) not in out:
            out.append(int(text))
    return tuple(out[:MAX_EMOJI_IDS])


def settings_of(cfg: Any) -> Settings:
    """From a ``ShadesConfig`` or a dict. Never raises."""
    extra = _extra(cfg)
    raw_e = extra.get("server_emojis") if isinstance(extra.get("server_emojis"), dict) else {}
    raw_g = extra.get("gifs") if isinstance(extra.get("gifs"), dict) else {}
    raw_j = extra.get("jokes") if isinstance(extra.get("jokes"), dict) else {}
    frequency = raw_g.get("frequency", DEFAULT_GIF_FREQUENCY)
    if frequency not in GIF_FREQUENCIES:
        frequency = DEFAULT_GIF_FREQUENCY
    banks = raw_g.get("banks", list(GIF_BANKS))
    banks = tuple(b for b in GIF_BANKS if isinstance(banks, list) and b in banks)
    return Settings(
        emojis=EmojiSettings(favorites=_ids(raw_e.get("favorites")),
                             excluded=_ids(raw_e.get("excluded"))),
        gifs=GifSettings(frequency=frequency, banks=banks),
        jokes=JokeSettings(allow_dark=raw_j.get("allow_dark") is True,
                           allow_adult=raw_j.get("allow_adult") is True))


def validate(config: Dict[str, Any]) -> None:
    """Strict check of the three keys when present (raises :class:`ExpressionError`)."""
    raw = config.get("server_emojis")
    if raw is not None:
        if not isinstance(raw, dict) or set(raw) - {"favorites", "excluded"}:
            raise ExpressionError("server_emojis")
        for key in ("favorites", "excluded"):
            value = raw.get(key, [])
            if not isinstance(value, list) or len(value) > MAX_EMOJI_IDS or any(
                    not str(v).isdigit() or not 15 <= len(str(v)) <= 22 for v in value):
                raise ExpressionError("server_emojis")
    raw = config.get("gifs")
    if raw is not None:
        if not isinstance(raw, dict) or set(raw) - {"frequency", "banks"}:
            raise ExpressionError("gifs")
        if raw.get("frequency", DEFAULT_GIF_FREQUENCY) not in GIF_FREQUENCIES:
            raise ExpressionError("gifs")
        banks = raw.get("banks", list(GIF_BANKS))
        if not isinstance(banks, list) or any(b not in GIF_BANKS for b in banks):
            raise ExpressionError("gifs")
    raw = config.get("jokes")
    if raw is not None:
        if not isinstance(raw, dict) or set(raw) - {"allow_dark", "allow_adult"} or any(
                not isinstance(raw.get(k, False), bool) for k in ("allow_dark", "allow_adult")):
            raise ExpressionError("jokes")
