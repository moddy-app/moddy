"""What follows a move from Manage: the pure rules, the arrival message and its
translations."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.managemigration import onboarding as rules
from utils import manage_onboarding_views as views

ROOT = Path(__file__).resolve().parents[2]
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def transfer(modules=None, state="done", origin="auto"):
    return {"id": "t1", "state": state, "origin": origin, "actor_id": 10,
            "modules": modules or {}}


def lookup(**modules):
    return {"v": 1, "present": True, "state": "active",
            "modules": {k: {"configured": v, "enabled": v} for k, v in modules.items()}}


def render(plan, locale="fr"):
    content, variables = views.arrival_content(
        plan, locale, guild_id=900, server="Le Repaire", name="Camille", badge="")
    return content.render(variables)


# --------------------------------------------------------------------------- #
# Variants and conditional lines
# --------------------------------------------------------------------------- #

def test_variants():
    plan = rules.plan_arrival(transfer({"welcome": "done"}), lookup(welcome=True))
    assert plan.variant == rules.WITH and plan.done == ["welcome"]
    assert rules.plan_arrival(transfer(), lookup()).variant == rules.WITHOUT
    assert rules.plan_arrival(transfer(), None).variant == rules.WITHOUT
    assert rules.plan_arrival(transfer(state="failed"), None).variant == rules.FAILURE
    assert rules.plan_arrival(transfer({"logs": "failed"}), lookup()).variant == rules.FAILURE
    assert rules.plan_arrival(transfer({"logs": "later"}),
                              lookup(logs=True)).variant == rules.PARTIAL
    assert rules.plan_arrival(transfer(state="importing"), None) is None


def test_modules_never_switched_on_are_not_listed_as_not_taken():
    plan = rules.plan_arrival(transfer(), lookup(giveaways=False, counting=True))
    assert plan.not_taken == ["counting"]


def test_modules_moddy_has_are_not_said_to_be_missing():
    plan = rules.plan_arrival(transfer(), lookup(appeals=True, bingo=True))
    assert (plan.not_taken, plan.set_up) == (["bingo"], ["appeals"])
    body = render(plan).body
    assert "**modules à régler vous-même :** appels" in body.lower()
    assert "appels" not in body.lower().split("**modules non repris :**")[1].split("\n")[0]


def test_texts_of_the_ticket_and_conditional_lines():
    body = render(rules.plan_arrival(
        transfer({"welcome": "done", "modmail": "later"}),
        lookup(welcome=True, modmail=True, counting=True))).body
    assert body.startswith("Bonjour **Camille**,")
    assert "Le transfert depuis Manage est terminé" in body
    assert "**Modules pas encore prêts :**" in body
    assert "**Modules non repris :**" in body
    assert body.index("**Modules non repris") < body.index("L’équipe de Moddy et de Manage")
    assert body.endswith("L’équipe de Moddy et de Manage")


@pytest.mark.parametrize("modules,state,rows", [
    ({"welcome": "done"}, "done", 1), ({"welcome": "done", "logs": "failed"}, "done", 2),
    ({}, "done", 1), ({}, "failed", 1)])
def test_arrival_message_title_link_and_single_setup_button(modules, state, rows):
    plan = rules.plan_arrival(transfer(modules, state), lookup())
    content, variables = views.arrival_content(
        plan, "fr", guild_id=900, server="Le [Repaire]", name="Camille", badge="")
    parts = views.arrival_view(plan, content, variables, 900, "fr").to_components()
    title, body = (c["content"] for c in parts[0]["components"])
    assert title.startswith("### ")
    assert r"[**Le \[Repaire\]**](https://discord.com/channels/900)" in body
    buttons = [b["label"] for row in parts[1:] for b in row["components"]]
    assert len(parts) == 1 + rows
    assert "Configuration rapide" not in buttons and "Configuration rapide" not in body
    assert buttons.count("Configurer pour moi") == (0 if state == "failed" else 1)


def test_no_conditional_line_when_nothing_to_say():
    body = render(rules.plan_arrival(transfer({"welcome": "done"}), lookup(welcome=True))).body
    for absent in ("pas encore prêts", "non repris", "à choisir", "à reprendre"):
        assert absent not in body


def test_kept_and_failed_lines():
    body = render(rules.plan_arrival(
        transfer({"welcome": "done", "logs": "kept", "levels": "failed"}), lookup())).body
    assert "**Modules à choisir :**" in body and "**Modules à reprendre :**" in body


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("modules,state", [
    ({"welcome": "done", "modmail": "later", "logs": "kept", "levels": "failed"}, "done"),
    ({}, "done"), ({"logs": "later"}, "done"), ({}, "failed"),
])
def test_every_variant_renders_in_every_language(locale, modules, state):
    plan = rules.plan_arrival(transfer(modules, state), lookup(counting=True))
    rendered = render(plan, locale)
    for text in (rendered.title, rendered.body):
        assert "[manage_onboarding" not in text
        assert not any("{%s}" % name in text for name in ("server", "name", "badge", "config"))


def test_locales_hold_the_same_keys():
    def keys(tree, prefix=""):
        found = set()
        for name, value in tree.items():
            found |= keys(value, f"{prefix}{name}.") if isinstance(value, dict) \
                else {prefix + name}
        return found

    trees = {locale: json.loads((ROOT / "locales" / f"{locale}.json").read_text("utf-8"))
             ["manage_onboarding"] for locale in LOCALES}
    for locale in LOCALES[1:]:
        assert keys(trees[locale]) == keys(trees["fr"]), locale
    for module_id in rules.PROPOSALS:
        assert f"proposal.{module_id}.body" in keys(trees["fr"])
    for pack in rules.PACKS.values():
        for module_id in pack:
            assert f"step.{module_id}.about" in keys(trees["fr"]), module_id


# --------------------------------------------------------------------------- #
# Founder badge, recaps, proposals, packs
# --------------------------------------------------------------------------- #

def test_founder_deadline_is_paris_time():
    paris = timezone(timedelta(hours=1))
    assert rules.founder_eligible(transfer(), datetime(2027, 1, 15, 23, 59, 59, tzinfo=paris))
    assert not rules.founder_eligible(transfer(), datetime(2027, 1, 16, 0, 0, tzinfo=paris))
    assert not rules.founder_eligible(transfer(state="failed"), rules.utcnow())


def test_premium_eligibility_needs_an_enabled_module():
    assert rules.premium_eligible(lookup(welcome=True))
    assert not rules.premium_eligible(lookup(welcome=False))
    assert not rules.premium_eligible(None)


def test_recap_window():
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert rules.recap_due(start, 7, start + timedelta(days=6)) is None
    assert rules.recap_due(start, 7, start + timedelta(days=7)) is True
    assert rules.recap_due(start, 7, start + timedelta(days=20)) is False


def test_two_refusals_silence_for_thirty_days():
    now = rules.utcnow()
    count, until = rules.after_refusal(0, now)
    assert until is None
    _, until = rules.after_refusal(count, now)
    assert until == now + timedelta(days=30)


def test_packs():
    assert rules.PACKS["community"] == ("welcome_channel", "auto_role", "starboard")
    assert rules.next_step("community", 0, {"welcome_channel"}) == 1
    assert rules.next_step("community", 0, set(rules.PACKS["community"])) is None
    assert rules.pack_of("one-altguard") == ("altguard",)
    assert rules.pack_of("nope") == ()
