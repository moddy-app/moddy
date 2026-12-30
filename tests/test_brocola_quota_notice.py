"""The quota refusal says when the limit resets."""

import asyncio

import pytest

from services.brocoli_client import BrocoliClient, BrocoliError
from utils import brocoli_views


def test_retry_after_reaches_the_error():
    with pytest.raises(BrocoliError) as caught:
        BrocoliClient._raise_for_status(429, "", "3600")
    assert caught.value.code == "quota" and caught.value.retry_after == 3600


def test_the_card_shows_a_short_time_timestamp(monkeypatch):
    monkeypatch.setattr(brocoli_views.time, "time", lambda: 1_798_663_199.0)

    async def go():
        view = brocoli_views.notice_card("quota", "fr", retry_after=60)
        assert "<t:1798663260:t>" in str(view.to_components())

    asyncio.run(go())