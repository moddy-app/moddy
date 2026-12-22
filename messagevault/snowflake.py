"""Discord snowflake <-> time arithmetic (pure, no discord.py import).

A snowflake carries its creation time in its top 42 bits (milliseconds since
the Discord epoch). The vault leans on it twice: a message id tells *which
day* (key, storage channel) and *which packet* (time window) hold the
message, so nothing has to be indexed.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

DISCORD_EPOCH_MS = 1420070400000


def snowflake_ms(snowflake: int) -> int:
    """Unix time in milliseconds at which ``snowflake`` was created."""
    return (int(snowflake) >> 22) + DISCORD_EPOCH_MS


def ms_to_snowflake(ms: int) -> int:
    """Lowest snowflake created at ``ms`` (usable as an ``after=`` bound)."""
    return max(0, int(ms) - DISCORD_EPOCH_MS) << 22


def ms_to_day(ms: int) -> date:
    """UTC calendar day of a Unix time in milliseconds."""
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date()


def ms_to_datetime(ms: int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)


def datetime_to_ms(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)
