"""shades/personality/lint.py: per-language tics, local fixes, regeneration flag."""

from __future__ import annotations

import pytest

from shades.personality.lint import lint


@pytest.mark.parametrize("lang,text,gone,kept", [
    ("fr", "Bien sûr ! Je vais bien. N'hésite pas à revenir.", ["Bien sûr", "N'hésite"], "Je vais bien."),
    ("en", "Great question! Pizza wins. Feel free to ask more.", ["Great question", "Feel free"], "Pizza wins."),
    ("es", "¡Claro! El lunes. No dudes en preguntar.", ["¡Claro", "No dudes"], "El lunes."),
    ("pt", "Com certeza! Segunda-feira. Não hesite em perguntar.", ["Com certeza", "Não hesite"], "Segunda-feira."),
    ("de", "Natürlich! Am Montag. Zögere nicht zu fragen.", ["Natürlich", "Zögere"], "Am Montag."),
])
def test_service_phrases_removed_per_language(lang, text, gone, kept):
    r = lint(text, lang)
    for phrase in gone:
        assert phrase not in r.text
    assert kept in r.text
    assert not r.needs_regen
    assert "opener" in r.issues and "service_or_meta" in r.issues


def test_meta_sentence_and_filler_closer():
    r = lint("En tant qu'IA, je ne mange pas. Mais la raclette gagne. J'espère que ça t'aide.", "fr")
    assert r.text == "Mais la raclette gagne."
    assert {"service_or_meta", "closer"} <= set(r.issues)


def test_curly_apostrophes_are_matched():
    assert "hésite" not in lint("Oui. N’hésite pas à demander.", "fr").text


def test_english_tics_caught_in_another_language():
    assert "Feel free" not in lint("Ja. Feel free to ask.", "de").text


def test_exclamations_and_emojis_trimmed():
    r = lint("Trop bien!!! Vraiment! Oui! Encore! 🎉🔥😂", "fr", emojis="rarely")
    assert "!!" not in r.text and r.text.count("!") == 1
    assert r.text.count("🎉") == 1 and "🔥" not in r.text
    r = lint("ok 🎉", "fr", emojis="never")
    assert r.text == "ok"


def test_markdown_in_chat_asks_for_one_regeneration():
    r = lint("## Titre\n- **un**\n- deux", "fr")
    assert r.needs_regen and "bullets" in r.issues
    assert "#" not in r.text and "**" not in r.text


def test_long_content_keeps_its_structure():
    rules = "Règles :\n- pas de spam\n- pas d'insultes"
    assert lint(rules, "fr", long_request=True).text == rules


def test_code_blocks_untouched():
    text = "Voilà :\n```py\n# - not a bullet!!!\nprint('Bien sûr !')\n```"
    assert lint(text, "fr").text == text


def test_nothing_left_means_regenerate():
    r = lint("Bien sûr !", "fr")
    assert r.text == "" and r.needs_regen


def test_isolated_short_answer_untouched():
    for text in ("ok", "non.", "Ça dépend du jour, honnêtement."):
        r = lint(text, "fr")
        assert r.text == text and r.issues == []
