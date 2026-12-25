"""Personal data held by the backend: dashboard sessions, Brocoli, linked roles, Lineup.

``POST /internal/privacy/{export,erase}`` on the API, body signed with
``TASK_STREAM_SECRET`` like the Stripe admin actions. Contract:
``docs/PRIVACY.md`` in website-backend, docs/features/PRIVACY.md here.
"""

from __future__ import annotations

from typing import Any, Dict, List
from uuid import uuid4

import aiohttp

import config
from services.stripe_admin_client import sign_event

TIMEOUT = aiohttp.ClientTimeout(total=30)


class BackendPrivacyError(Exception):
    """The backend did not do what was asked."""


async def _call(operation: str, user_id: int, **fields) -> Dict[str, Any]:
    if not config.TASK_STREAM_SECRET:
        raise BackendPrivacyError("TASK_STREAM_SECRET is not set")
    event = sign_event({"type": "privacy_request", "action": operation,
                        "request_id": str(uuid4()), "discord_id": str(user_id),
                        **fields},
                       config.TASK_STREAM_SECRET)
    url = f"{config.BROCOLI_API_URL.rstrip('/')}/internal/privacy/{operation}"
    # One short-lived session: this is called a few times a day.
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        async with session.post(url, json=event) as response:
            if response.status != 200:
                raise BackendPrivacyError(f"HTTP {response.status}")
            return await response.json()


async def export_person(user_id: int) -> Dict[str, Any]:
    return (await _call("export", user_id))["data"]


async def erase_person(user_id: int, parts: List[str]) -> None:
    """Erase ``parts`` (safe to repeat). Raises unless all are confirmed erased."""
    result = await _call("erase", user_id, parts=parts)
    if result.get("erased") is not True:
        raise BackendPrivacyError(f"not erased: {result.get('failed')}")
