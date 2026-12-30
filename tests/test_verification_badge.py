"""The verification badge shown after a name."""

from utils import emojis

BADGE = "<:verified:1495533349266264230>"


def test_the_badge_is_a_plain_emoji_while_the_link_is_off():
    assert emojis.format_verification_badge(BADGE) == BADGE
    assert emojis.format_verification_badge("") == ""


def test_the_link_can_be_turned_back_on(monkeypatch):
    monkeypatch.setattr(emojis, "LINK_VERIFICATION_BADGES", True)
    assert emojis.format_verification_badge(BADGE) == f"[{BADGE}]({emojis.DOCS_VERIFIED_URL})"
