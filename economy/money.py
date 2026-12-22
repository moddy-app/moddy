"""The two kinds of money (pure): Oddies, and a server's own currency.

- **Oddies** are Moddy's: one balance per member, valid in every server that
  uses them. What earns them is fixed here, with a daily limit, and no server
  can give any: a price in Oddies means the same thing everywhere.
- **A server's currency** stays in that server, which names it and decides
  what earns it.

A balance is stored per *scope*: 0 for Oddies, the server id otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Optional

ODDIES, SERVER = "oddies", "server"
CURRENCIES = (ODDIES, SERVER)

ODDIES_SCOPE = 0
ODDIES_NAME = "Oddies"
#: The only sources a server cannot make generous by itself.
ODDIES_AMOUNTS = {
    "message": {"min": 1, "max": 3, "cooldown": 60},
    "voice": {"min": 1, "max": 1},
    "bump": {"amount": 20},
}
ODDIES_DAILY_LIMIT = 200          # everything above, per day, all servers together
ODDIES_DAILY_GIFT = 50

MAX_PRICE = 1_000_000_000
MAX_BALANCE = 1_000_000_000_000
#: Consecutive days after which the daily gift stops growing (then twice as big).
STREAK_DAYS = 11


def scope_of(currency: str, guild_id: int) -> int:
    return ODDIES_SCOPE if currency == ODDIES else guild_id


def daily_gift(base: int, streak: int, *, grows: bool = True) -> int:
    """What day ``streak`` in a row gives: 10 % more each day, up to double."""
    return base + (base * (min(max(streak, 1), STREAK_DAYS) - 1) // 10 if grows else 0)


def today() -> date:
    """The daily gift and the daily limit both turn at midnight UTC."""
    return datetime.now(timezone.utc).date()


def next_day() -> datetime:
    return datetime.combine(today() + timedelta(days=1), datetime.min.time(), timezone.utc)


def number(value: int) -> str:
    """``12 480``: thousands apart, readable in every language."""
    return f"{value:,}".replace(",", " ")


@dataclass(frozen=True)
class Currency:
    """The money of a server, ready to be written in a message."""

    kind: str
    name: str
    #: An emoji Moddy can use, or nothing: the name is then written instead.
    symbol: Optional[str] = None

    def amount(self, value: int) -> str:
        return f"`{number(value)}` {self.symbol or self.name}"

    def plain(self, value: int) -> str:
        """Without markdown: a select option, a picture."""
        return f"{number(value)} {self.name}"


async def currency_of(bot: Any, config: Mapping[str, Any], locale: str) -> Currency:
    """The currency of a normalized Economy config."""
    from utils.i18n import t

    if config["currency"] == ODDIES:
        emojis = getattr(bot, "economy_emojis", None)
        coin = await emojis.get("oddie") if emojis is not None else None
        return Currency(ODDIES, ODDIES_NAME, str(coin) if coin else None)
    return Currency(SERVER, config["currency_name"] or t(
        "modules.economy.default_currency", locale=locale), config["currency_emoji"])
