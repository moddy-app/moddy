"""Command-only channels."""

from types import SimpleNamespace as NS

from actions.adapters.text.replies import ReplyTracker
from core.commandonly import rules

CONFIG = rules.normalize_config({"channel_ids": ["1"], "exempt_role_ids": [7]})


def message(*, channel=1, parent=None, author=2, bot=False, roles=(), manage=False,
            system=False, slash=False):
    return NS(
        guild=NS(), webhook_id=None, interaction_metadata=NS() if slash else None,
        is_system=lambda: system,
        author=NS(id=author, bot=bot, roles=[NS(id=r) for r in roles]),
        channel=NS(id=channel, parent_id=parent,
                   permissions_for=lambda m: NS(manage_messages=manage)))


def removes(msg, **changes):
    return rules.removes(msg, {**CONFIG, **changes}, own_id=99)


def test_a_typed_message_is_removed_in_the_channel_and_its_threads():
    assert removes(message())
    assert removes(message(channel=5, parent=1))
    assert not removes(message(channel=5))


def test_exceptions():
    assert not removes(message(roles=[7]))
    assert not removes(message(manage=True))
    assert not removes(message(system=True))


def test_bots():
    assert not removes(message(bot=True))
    assert removes(message(bot=True), delete_bots=True)
    assert not removes(message(bot=True, slash=True), delete_bots=True)
    assert not removes(message(bot=True, author=99), delete_bots=True)


def test_defaults():
    assert CONFIG["warning"] is True and CONFIG["delete_bots"] is False


def test_a_kept_line_does_not_take_its_answer_with_it():
    import asyncio

    tracker = ReplyTracker(NS())
    deleted = []

    async def delete(*args):
        deleted.append(args)

    tracker._delete = delete

    async def go():
        tracker.keep(NS(id=10))
        with tracker.running(10):
            await tracker.deleted([10])
            await tracker.record(10, NS(id=11), 1)
        await tracker.deleted([10])

    asyncio.run(go())
    assert not deleted


def test_config_opens_the_wizard_until_a_channel_is_set():
    import asyncio

    from modules.configs import command_only_config as ui_

    async def go():
        for stored in (None, {"warning": False}, {"channel_ids": []}):
            view = ui_.build(None, 1, 2, "fr", stored)
            assert isinstance(view, ui_.CommandOnlyWizardChannelView)
        home = ui_.build(None, 1, 2, "fr", {"channel_ids": [5]})
        assert isinstance(home, ui_.CommandOnlyConfigView)
        for cls in (ui_.CommandOnlyWizardWarningView, ui_.CommandOnlyWizardBotsView):
            cls(None, 1, "fr").to_components()

    asyncio.run(go())