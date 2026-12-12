"""shades/wake.py: who is calling the shade."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shades.builtin import MODDY
from shades.wake import AMBIGUOUS, KIND_MENTION, KIND_NAME, KIND_REPLY, STRONG, detect

BOT = 999
NAMES = MODDY.wake_names()


def msg(content="", mentions_bot=False, reply_to_author_id=None):
    return SimpleNamespace(content=content, mentions_bot=mentions_bot,
                           reply_to_author_id=reply_to_author_id)


def test_mention_wins():
    s = detect(msg("salut tout le monde", mentions_bot=True), NAMES, BOT)
    assert (s.kind, s.strength) == (KIND_MENTION, STRONG)


def test_reply_to_the_bot():
    s = detect(msg("ok merci", reply_to_author_id=BOT), NAMES, BOT)
    assert (s.kind, s.strength) == (KIND_REPLY, STRONG)
    assert detect(msg("ok merci", reply_to_author_id=123), NAMES, BOT) is None


@pytest.mark.parametrize("text", [
    "Moddy tu peux m'aider ?", "moddy, c'est quoi la règle 3", "hey moddy",
    "Salut Moddy !", "merci, moddy", "MODDY???", "ok moddy",
])
def test_name_as_address_is_strong(text):
    s = detect(msg(text), NAMES, BOT)
    assert s is not None and (s.kind, s.strength) == (KIND_NAME, STRONG), text


@pytest.mark.parametrize("text", [
    "le bot moddy est cool", "j'aime bien moddy", "franchement moddy répond vite",
])
def test_name_in_the_middle_is_ambiguous(text):
    s = detect(msg(text), NAMES, BOT)
    assert s is not None and s.strength == AMBIGUOUS, text


@pytest.mark.parametrize("text", ["Móddy, aide-moi", "MÔDDY tu es là", "mdody, tu es là",
                                  "modddy aide", "mody, une question"])
def test_case_accents_and_typos(text):
    assert detect(msg(text), NAMES, BOT) is not None, text


@pytest.mark.parametrize("text", [
    "il est moody aujourd'hui", "c'est muddy dehors", "noddy est un dessin animé",
    "demande à un modo", "change le mode", "mon daddy", "bonjour à tous",
    "moddyfication", "", "   ",
])
def test_no_false_positive(text):
    assert detect(msg(text), NAMES, BOT) is None, text


def test_names_are_a_parameter_and_multi_word():
    names = ("Captain Hook", "Hooky")
    assert detect(msg("captain hook, viens"), names, BOT).strength == STRONG
    assert detect(msg("j'ai vu captain hook hier"), names, BOT).strength == AMBIGUOUS
    assert detect(msg("hooky ?"), names, BOT).matched == "Hooky"
    assert detect(msg("moddy ?"), names, BOT) is None
    # fuzzy matching only for single-word names
    assert detect(msg("captian hok viens"), names, BOT) is None


def test_short_alias_has_no_fuzzy():
    names = ("Bob",)
    assert detect(msg("bob, ça va"), names, BOT) is not None
    assert detect(msg("bib, ça va"), names, BOT) is None
