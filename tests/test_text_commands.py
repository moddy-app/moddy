"""Text commands (MDY-190): one declaration, ``!ban`` and ``/ban``."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Optional, Union
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from discord import app_commands
from discord.ext import commands

from actions.adapters.text import catalogue, permissions
from actions.adapters.text.catalogue import Entry
from actions.adapters.text.interaction import TextInteraction, adopt, is_interactive
from actions.adapters.text.parser import Plan, UsageError, parse, syntax
from moddy.app_commands import (
    CommandTree, Duration, is_duration, normalize_duration, surfaces, surfaces_of,
)
from tests.text_fakes import (
    COGS, GUILD, FakeBot, load, make_channel, make_click, make_guild, make_member, make_message,
    run, texts,
)
from utils.i18n import i18n

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
MODS = discord.Permissions(
    ban_members=True, kick_members=True, moderate_members=True, manage_messages=True,
    manage_channels=True, manage_guild=True, view_channel=True, send_messages=True,
    read_message_history=True, use_application_commands=True)


class Sample(commands.Cog):
    """What a developer writes: nothing about text anywhere."""

    calls: list = []

    @app_commands.command(name="greet", description="Say hello")
    async def greet(self, interaction, member: discord.Member, times: app_commands.Range[int, 1, 5] = 1,
                    note: Optional[str] = None):
        self.calls.append((member.id, times, note, interaction.extras.get("surface")))
        await interaction.response.send_message("hello", ephemeral=True)

    @app_commands.command(name="slash-one", description="Slash only")
    @surfaces("slash")
    async def slash_one(self, interaction):
        self.calls.append("slash")

    @app_commands.command(name="text-one", description="Text only")
    @surfaces("text", aliases=("t1",))
    async def text_one(self, interaction):
        self.calls.append("text")
        await interaction.response.send_message("ok")

    @app_commands.command(name="secret", description="Private")
    @surfaces(private=True)
    async def secret(self, interaction):
        self.calls.append(("secret", type(interaction).__name__))

    @app_commands.command(name="form", description="Opens a form")
    async def form(self, interaction, text: Optional[str] = None):
        await interaction.response.send_modal(MagicMock())


@pytest.fixture
def world():
    """bot, guild, channel, moderator, target."""
    Sample.calls = []

    async def build():
        bot = FakeBot()
        await bot.add_cog(Sample())
        return bot

    bot = run(build())
    guild = make_guild(bot)
    return SimpleNamespace(bot=bot, guild=guild, channel=make_channel(guild),
                           mod=make_member(guild, position=10, permissions=MODS, name="mod"),
                           target=make_member(guild, position=1, name="target"))


def say(world, content, *, author=None, channel=None, **kwargs):
    message = make_message(author or world.mod, channel or world.channel, content, **kwargs)
    return run(world.bot.text_commands.handle(message)), message


def answer(channel) -> str:
    return texts(channel.sent[-1].kwargs["view"])


# --------------------------------------------------------------------------- #
# QA 1 & 2: declared once, limited in one line
# --------------------------------------------------------------------------- #

def test_a_new_command_works_in_text_without_any_code(world):
    handled, message = say(world, f"!greet {world.target.mention} 3 how are you")
    assert handled and Sample.calls == [(world.target.id, 3, "how are you", "text")]
    sent = world.channel.sent[0].kwargs
    assert sent["content"] == "hello"
    assert sent["reference"] == ("reference", message.id) and sent["mention_author"] is False
    assert not sent["allowed_mentions"].everyone and not sent["allowed_mentions"].users
    assert [e for e, _ in world.bot.events] == ["app_command_completion"]


def test_slash_only_and_text_only(world):
    assert say(world, "!slash-one")[0] is False
    assert say(world, "!text-one")[0] and say(world, "!T1")[0]
    assert Sample.calls == ["text", "text"]
    published = {c.name for c in world.bot.tree.get_commands()}
    assert "slash-one" in published and "text-one" not in published


def test_decorator_order_and_copies():
    @surfaces("slash")
    @app_commands.command(name="a", description="x")
    async def above(interaction): ...

    @app_commands.command(name="b", description="x")
    @surfaces("slash")
    async def below(interaction): ...

    group = app_commands.Group(name="g", description="x")
    rebuilt = group.command(name="c", description="x")(below.callback)
    assert all(surfaces_of(c).names == {"slash"} for c in (above, below, rebuilt))
    with pytest.raises(ValueError):
        surfaces("prefix")


def test_a_text_only_subcommand_of_a_slash_group_is_refused():
    group = app_commands.Group(name="g", description="x")

    @group.command(name="c", description="x")
    @surfaces("text")
    async def child(interaction): ...

    bot = FakeBot()
    with pytest.raises(TypeError, match="text-only"):
        bot.tree.add_command(group)
    surfaces("text")(group)
    bot.tree.add_command(group)
    assert bot.tree.get_commands() == []


def test_the_real_bot_uses_the_filtering_tree():
    from pathlib import Path
    assert "tree_cls=CommandTree" in Path("bot.py").read_text()
    assert issubclass(CommandTree, app_commands.CommandTree)


# --------------------------------------------------------------------------- #
# Which messages are commands
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("content", [
    "hello", "!", "! greet", "!unknown", "!!greet", "greet", "!d.jsk", ""])
def test_other_messages_are_left_alone(world, content):
    assert say(world, content)[0] is False
    assert world.channel.sent == []


def test_bots_and_webhooks_are_ignored(world):
    world.mod.bot = True
    assert say(world, "!text-one")[0] is False


def test_the_mention_is_a_prefix_and_the_syntax_shows_the_real_one(world):
    world.bot.prefix = "?"
    assert say(world, "<@700000000000000003> text-one")[0]
    assert Sample.calls == ["text"]
    say(world, "<@700000000000000003>  greet")
    assert "`?greet <member>" in answer(world.channel)


def test_silent_where_moddy_or_the_member_cannot(world):
    muted = make_channel(world.guild, denied=("use_application_commands",))
    assert say(world, "!text-one", channel=muted)[0]
    world.guild.me.guild_permissions = discord.Permissions(view_channel=True)
    assert say(world, "!text-one")[0]
    assert Sample.calls == [] and muted.sent == [] and world.channel.sent == []


def test_pasting_commands_in_a_loop_is_throttled(world):
    for _ in range(12):
        say(world, "!text-one")
    assert len(Sample.calls) == 6
    assert len(world.channel.sent) == 7  # one notice, then silence


def test_an_error_in_the_dispatch_never_escapes(world):
    with patch.object(Sample, "calls", None):
        assert say(world, "!text-one")[0]
    assert isinstance(world.bot.errors[0], app_commands.CommandInvokeError)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def declared(function, name="ban"):
    return Entry(app_commands.Command(name=name, description="x", callback=function))


def read(world, function, line, **kwargs):
    entry = declared(function)
    message = make_message(world.mod, world.channel, line, **kwargs)
    interaction = TextInteraction(world.bot, message, entry.command, locale="fr",
                                  hand_off=AsyncMock())
    return run(parse(interaction, entry, line, prefix="!", locale="fr"))


async def sanction(interaction, user: discord.Member, duration: Optional[Duration] = None,
                   reason: Optional[app_commands.Range[str, 1, 40]] = None): ...


@pytest.mark.parametrize("line, duration, reason", [
    ("{u}", None, None),
    ("{u} 7j", "7d", None),
    ("{u} 7j spam de liens", "7d", "spam de liens"),
    ("7j {u} spam", "7d", "spam"),
    ("{u} 2 semaines raid", "2w", "raid"),
    ("{u} spam pendant 2h", None, "spam pendant 2h"),
    ("{u} perm raid", "permanent", "raid"),
    ("{u} durée:1h spam", "1h", "spam"),
    ("{u} spam durée:1h encore", "1h", "spam  encore"),
    ("{u} raison: spam  de liens", None, "spam  de liens"),
    ('{u} "3 fois"', None, "3 fois"),
    ("{u} 7j https://a.b/c?d=e:f", "7d", "https://a.b/c?d=e:f"),
    ("{u} a\nb", None, "a\nb"),
])
def test_sanction_lines(world, line, duration, reason):
    values = read(world, sanction, line.format(u=world.target.mention))
    assert (values["user"], values["duration"], values["reason"]) == (world.target, duration, reason)


def test_raw_ids_are_members(world):
    assert read(world, sanction, f"{world.target.id} spam")["user"] is world.target


@pytest.mark.parametrize("line, code", [
    ("", "missing"), ("spam", "invalid_user"), ("7j", "missing"),
    ("{u} " + "x" * 41, "too_long"), ("123456789012345678", "unknown_user"),
])
def test_bad_sanction_lines_say_why(world, line, code):
    world.bot.fetch_user = AsyncMock(side_effect=discord.NotFound(
        MagicMock(status=404, reason="x"), "unknown"))
    with pytest.raises(UsageError) as error:
        read(world, sanction, line.format(u=world.target.mention))
    assert error.value.code == code


def test_a_user_who_left_is_refused_like_the_slash_option(world):
    world.bot.fetch_user = AsyncMock(return_value=MagicMock(spec=discord.User))
    with pytest.raises(UsageError) as error:
        read(world, sanction, "123456789012345678")
    assert error.value.code == "not_a_member"


async def rephrase(interaction, text: str, style: Optional[app_commands.Choice[str]] = None): ...
app_commands.choices(style=[app_commands.Choice(name="Formal", value="formal"),
                            app_commands.Choice(name="Short", value="short")])(rephrase)


def test_an_option_after_a_required_text_must_be_named(world):
    values = read(world, rephrase, "short story about a cat")
    assert (values["text"], values["style"]) == ("short story about a cat", None)
    values = read(world, rephrase, "style:FORMAL hello you")
    assert values["text"] == "hello you" and values["style"].value == "formal"
    values = read(world, rephrase, "hello you style: short")
    assert values["text"] == "hello you" and values["style"].value == "short"
    with pytest.raises(UsageError) as error:
        read(world, rephrase, "style:loud hello")
    assert error.value.code == "invalid_choice"
    assert "`Formal`, `Short`" in texts(error.value.render("en-US"))


async def bounded(interaction, amount: app_commands.Range[int, 1, 1000],
                  who: Optional[discord.User] = None, here: Optional[bool] = None): ...


def test_numbers_and_booleans(world):
    values = read(world, bounded, f"10 {world.target.mention} oui")
    assert (values["amount"], values["who"], values["here"]) == (10, world.target, True)
    for line, code in (("1001", "out_of_range"), ("0", "out_of_range"), ("dix", "invalid_integer"),
                       ("10 11", "too_many"), ("10 here:maybe", "invalid_boolean")):
        with pytest.raises(UsageError) as error:
            read(world, bounded, line)
        assert error.value.code == code, line


async def channels(interaction, channel: Optional[discord.TextChannel] = None,
                   target: Optional[Union[discord.Member, discord.Role]] = None): ...


def test_channels_must_be_visible_to_the_author(world):
    seen, hidden = make_channel(world.guild), make_channel(world.guild, visible=False)
    voice = make_channel(world.guild)
    voice.type = discord.ChannelType.voice
    assert read(world, channels, seen.mention)["channel"] is seen
    for channel, code in ((hidden, "unknown_channel"), (voice, "wrong_channel_type")):
        with pytest.raises(UsageError) as error:
            read(world, channels, channel.mention)
        assert error.value.code == code


def test_mentionable_takes_a_role_or_a_member(world):
    role = MagicMock(spec=discord.Role, id=123456789012345678)
    world.guild.get_role = {role.id: role}.get
    assert read(world, channels, f"<@&{role.id}>")["target"] is role
    assert read(world, channels, world.target.mention)["target"] is world.target


async def picture(interaction, image: discord.Attachment, note: Optional[str] = None): ...


def test_files_come_from_the_message_or_the_one_it_answers(world):
    file = MagicMock(spec=discord.Attachment)
    assert read(world, picture, "hi", attachments=[file]) == {"image": file, "note": "hi"}
    other = make_message(world.target, world.channel, "", attachments=[file])
    assert read(world, picture, "", replied=other)["image"] is file
    with pytest.raises(UsageError) as error:
        read(world, picture, "")
    assert error.value.code == "missing_file"


@pytest.mark.parametrize("raw, value", [
    ("7j", "7d"), ("2 Heures", "2h"), ("1h30m", "1h30m"), ("1 mois", "30d"), ("1,5h", "1.5h"),
    ("perm", "permanent"), ("tomorrow 3pm", "tomorrow 3pm"), ("15h30", "15h30"), ("30", "30")])
def test_durations(raw, value):
    assert normalize_duration(raw) == value
    assert is_duration(raw) == (raw not in ("tomorrow 3pm", "15h30", "30"))


# --------------------------------------------------------------------------- #
# Permissions: what Discord does for /ban
# --------------------------------------------------------------------------- #

def guarded(**perms):
    async def callback(interaction): ...
    command = app_commands.Command(name="ban", description="x", callback=callback)
    command.default_permissions = discord.Permissions(**perms)
    command.guild_only = True
    return Entry(command)


def refused(world, entry, member=None, channel=None):
    try:
        run(permissions.check(world.bot.text_commands.rules, entry, member or world.target,
                              channel or world.channel))
    except permissions.MissingPermissions as exc:
        return exc.permissions
    except permissions.NotAllowed:
        return "server"
    return None


def test_default_permissions(world):
    assert refused(world, guarded(ban_members=True)) == ["ban_members"]
    assert refused(world, guarded(ban_members=True), world.mod) is None
    assert refused(world, guarded()) == ["administrator"]
    # Channel permissions follow the overwrites of the channel.
    closed = make_channel(world.guild, denied=("manage_messages",))
    assert refused(world, guarded(manage_messages=True), world.mod, closed) == ["manage_messages"]
    boss = make_member(world.guild, permissions=discord.Permissions(administrator=True))
    assert refused(world, guarded(manage_messages=True), boss, closed) is None


def test_the_group_carries_the_permissions_of_its_children(world):
    group = app_commands.Group(name="g", description="x", guild_only=True,
                               default_permissions=discord.Permissions(manage_guild=True))

    @group.command(name="c", description="x")
    async def child(interaction): ...

    assert refused(world, Entry(child)) == ["manage_guild"]


ROLE = 555000000000000001


@pytest.mark.parametrize("rules, verdict", [
    ([], ["ban_members"]),                                     # nothing said: defaults
    ([(ROLE, "role", True)], None),                            # opened to a role
    ([(ROLE, "role", False)], "server"),
    ([(GUILD, "role", False), (ROLE, "role", True)], None),    # a role beats @everyone
    ([(GUILD, "role", False)], "server"),
    ([(ROLE, "role", True), ("me", "user", False)], "server"),  # the member beats the roles
    ([(GUILD - 1, "channel", False), (ROLE, "role", True)], "server"),
    ([(GUILD - 1, "channel", False), ("here", "channel", True), (ROLE, "role", True)], None),
])
def test_integration_rules_of_the_server(world, rules, verdict):
    ids = {"me": world.target.id, "here": world.channel.id}
    world.target.roles = [SimpleNamespace(id=GUILD), SimpleNamespace(id=ROLE)]
    world.bot.text_commands.rules._fetch = AsyncMock(return_value={
        "ban": [(ids.get(i, i), kind, ok) for i, kind, ok in rules]} if rules else {})
    assert refused(world, guarded(ban_members=True)) == verdict


def test_a_rule_on_the_whole_app_restricts_but_never_opens(world):
    rules = world.bot.text_commands.rules
    rules._fetch = AsyncMock(return_value={"app": [(GUILD, "role", True)]})
    assert refused(world, guarded(ban_members=True)) == ["ban_members"]
    rules.forget(GUILD)
    rules._fetch = AsyncMock(return_value={"app": [(GUILD, "role", False)]})
    assert refused(world, guarded(ban_members=True), world.mod) == "server"


def test_rules_are_read_once_and_survive_an_outage(world):
    rules = world.bot.text_commands.rules
    rules._fetch = AsyncMock(return_value={"ban": [(GUILD, "role", False)]})
    for _ in range(3):
        assert refused(world, guarded(ban_members=True), world.mod) == "server"
    assert rules._fetch.await_count == 1
    rules._cache[GUILD] = (rules._cache[GUILD][0], 0)
    rules._fetch = AsyncMock(side_effect=RuntimeError("down"))
    assert refused(world, guarded(ban_members=True), world.mod) == "server"


def test_rules_are_mapped_from_the_discord_payloads(world):
    rules = permissions.CommandRules(world.bot)
    http = world.bot.http
    with patch.object(http, "get_guild_application_command_permissions", AsyncMock(return_value=[
            {"id": "9", "permissions": [{"id": str(ROLE), "type": 1, "permission": False}]},
            {"id": "42", "permissions": [{"id": "5", "type": 2, "permission": True}]}])), \
            patch.object(http, "get_global_commands", AsyncMock(return_value=[])), \
            patch.object(http, "get_guild_commands", AsyncMock(return_value=[
                {"id": "9", "name": "ban", "type": 1}])):
        assert run(rules._fetch(GUILD)) == {"ban": [(ROLE, "role", False)],
                                            "app": [(5, "user", True)]}


def test_guild_only_in_a_private_message(world):
    with pytest.raises(permissions.GuildOnly):
        permissions.check_context(guarded(), None)


def test_suspension_and_failed_checks_stop_the_command(world):
    world.bot.tree.interaction_check = AsyncMock(return_value=False)
    assert say(world, "!text-one")[0]
    assert Sample.calls == [] and world.bot.errors == []


# --------------------------------------------------------------------------- #
# Forms and private answers: the "Open" button
# --------------------------------------------------------------------------- #

def open_button(channel):
    return next(c for c in channel.sent[-1].kwargs["view"].walk_children()
                if isinstance(c, discord.ui.DynamicItem))


@pytest.mark.parametrize("line", ["!form", "!secret"])
def test_forms_and_private_answers_wait_for_a_click(world, line):
    _, message = say(world, line)
    button = open_button(world.channel)
    assert button.custom_id == f"moddy:text:open:{world.mod.id}:{message.id}"
    assert Sample.calls == [] and world.bot.events == []


def test_the_click_runs_the_same_command_for_real(world):
    say(world, "!secret")
    click = make_click(world.bot, world.mod, world.channel)
    run(open_button(world.channel).callback(click))
    assert Sample.calls == [("secret", "MagicMock")]
    assert click.type is discord.InteractionType.application_command
    assert click.message is None and click._cs_command.name == "secret"
    say(world, "!form")
    click = make_click(world.bot, world.mod, world.channel)
    run(open_button(world.channel).callback(click))
    click.response.send_modal.assert_awaited_once()


def test_only_the_author_opens_it_and_only_while_the_line_exists(world):
    from utils.errors import NotFound, NotYours
    _, message = say(world, "!secret")
    button = open_button(world.channel)
    with patch("actions.adapters.text.views.report_component_error", AsyncMock()) as report:
        run(button.callback(make_click(world.bot, world.target, world.channel)))
        assert isinstance(report.await_args.args[1], NotYours)
        message.content = "edited"
        run(button.callback(make_click(world.bot, world.mod, world.channel)))
        assert isinstance(report.await_args.args[1], NotFound)
        world.channel.messages.clear()
        run(button.callback(make_click(world.bot, world.mod, world.channel)))
        assert isinstance(report.await_args.args[1], NotFound)
    assert Sample.calls == []


def test_the_click_checks_the_permissions_again(world):
    run(load(world.bot, "cogs.cases_server"))
    say(world, "!cases")
    button = open_button(world.channel)
    world.mod.guild_permissions = discord.Permissions(view_channel=True, send_messages=True)
    run(button.callback(make_click(world.bot, world.mod, world.channel)))
    assert isinstance(world.bot.errors[-1], permissions.MissingPermissions)


def interaction_for(world, **kwargs):
    entry = declared(sanction)
    ix = TextInteraction(world.bot, make_message(world.mod, world.channel, "!x"), entry.command,
                         locale="en-US", hand_off=AsyncMock())
    ix.can_hand_off = True
    return ix


def test_a_private_answer_with_buttons_is_never_posted(world):
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="x", custom_id="x"))
    assert is_interactive(view)

    async def scenario(answer):
        ix = interaction_for(world)
        await answer(ix)
        assert ix.handed_off and ix._hand_off.await_count == 1
        await ix.followup.send("later", ephemeral=True)

    async def first(ix):
        await ix.response.send_message(view=view, ephemeral=True)

    async def after_defer(ix):
        await ix.response.defer(ephemeral=True)
        await ix.followup.send(view=view)

    async def edited(ix):
        await ix.response.defer(ephemeral=True)
        await ix.edit_original_response(view=view)

    for case in (first, after_defer, edited):
        run(scenario(case))
    assert world.channel.sent == []


def test_public_answers_and_links_are_posted(world):
    links = discord.ui.View()
    links.add_item(discord.ui.Button(label="x", url="https://moddy.app"))
    buttons = discord.ui.View()
    buttons.add_item(discord.ui.Button(label="x", custom_id="x"))

    async def scenario():
        ix = interaction_for(world)
        await ix.response.send_message(view=links, ephemeral=True)
        await ix.followup.send(view=buttons)
        with pytest.raises(discord.InteractionResponded):
            await ix.response.defer()
        ix = interaction_for(world)
        await ix.response.defer(thinking=True)
        await ix.edit_original_response(content=None, view=buttons, attachments=[])
        await ix.edit_original_response(content="done", view=None)

    run(scenario())
    assert len(world.channel.sent) == 3
    assert "content" not in world.channel.sent[2].kwargs
    world.channel.sent[2].edit.assert_awaited_once_with(content="done", view=None)


def test_adopted_clicks_and_messages_are_the_text_surface(world):
    from actions.adapters.slash import context_from_interaction
    from actions.spec import ACTOR_SURFACES
    from db.repositories.actions import SURFACES
    click = make_click(world.bot, world.mod, world.channel)
    adopt(click, declared(sanction).command)
    for interaction in (click, interaction_for(world)):
        assert context_from_interaction(interaction).actor.surface == "text"
    assert ACTOR_SURFACES["text"] == "human" and "text" in SURFACES


def test_open_button_is_persistent():
    from utils.persistent_views import _collect_persistent_view_classes
    names = {c.__name__ for c in _collect_persistent_view_classes()}
    assert {"OpenCommandView", "HelpListView"} <= names


# --------------------------------------------------------------------------- #
# QA 3: !ban = /ban
# --------------------------------------------------------------------------- #

@pytest.fixture
def moderation(world):
    bot = world.bot
    run(load(bot, "cogs.moderation_commands", "cogs.channel_moderation"))
    bot.cases = SimpleNamespace(record_sanction=AsyncMock(
        return_value={"id": 1, "reference": "A7F2K9"}))
    bot.notifications = SimpleNamespace(send_dm=AsyncMock())
    return world


async def slash(world, name, **params):
    """What discord.py does with ``/name``."""
    click = make_click(world.bot, world.mod, world.channel)
    click.type = discord.InteractionType.application_command
    command = next(e.command for e in catalogue.entries(world.bot) if e.name == name)
    values = {p.name: p.default for p in command._params.values()}
    values.update({k: await command._params[k].transform(click, v) for k, v in params.items()})
    await command._do_call(click, values)
    return click


@pytest.mark.parametrize("name, typed, params", [
    ("ban", "7j spam de liens", {"duration": "7j", "reason": "spam de liens"}),
    ("ban", "spam", {"reason": "spam"}),
    ("mute", "2h insultes", {"duration": "2h", "reason": "insultes"}),
    ("kick", "raid", {"reason": "raid"}),
    ("warn", "flood", {"reason": "flood"}),
])
def test_text_and_slash_do_the_same_thing(moderation, name, typed, params):
    world, outcomes = moderation, []

    def outcome():
        case = world.bot.cases.record_sanction.await_args
        dm = world.bot.notifications.send_dm.await_args
        discord_calls = [(c.args, {k: v for k, v in c.kwargs.items() if k != "delete_message_seconds"})
                         for c in (*world.guild.ban.await_args_list,
                                   *world.target.kick.await_args_list,
                                   *world.target.timeout.await_args_list)]
        kwargs = dict(case.kwargs) if case else None
        if kwargs:
            expires = kwargs.pop("expires_at")
            left = expires and expires - discord.utils.utcnow()
            kwargs["left"] = left and round(left / timedelta(minutes=1))
        body = dm.kwargs["content"].body.split("**Expires")[0]
        for mock in (world.bot.cases.record_sanction, world.bot.notifications.send_dm,
                     world.guild.ban, world.target.kick, world.target.timeout):
            mock.reset_mock()
        return kwargs, [str(c)[:60] for c in discord_calls], dm.kwargs["content"].template_id, \
            dm.args, body[:80]

    say(world, f"!{name} {world.target.mention} {typed}")
    assert world.bot.errors == []
    outcomes.append(outcome())
    click = run(slash(world, name, user=world.target, incognito=False, **params))
    outcomes.append(outcome())
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] is None if name == "kick" else outcomes[0][0]["reason"] == params["reason"]
    # The same confirmation too, public in text.
    assert answer(world.channel) == texts(click.followup.send.await_args.kwargs["view"])


@pytest.mark.parametrize("name", ["ban", "kick", "mute", "warn"])
def test_a_typed_sanction_without_a_reason_applies_at_once(moderation, name):
    from utils.sanction_edit_views import EditSanctionButton

    world = moderation
    say(world, f"!{name} {world.target.mention}")
    assert world.bot.errors == []
    done = {"ban": world.guild.ban, "kick": world.target.kick, "mute": world.target.timeout,
            "warn": world.bot.cases.record_sanction}[name]
    done.assert_awaited_once()
    assert "No reason specified" in done.await_args.kwargs["reason"]
    assert "No reason specified" in answer(world.channel)
    view = world.channel.sent[-1].kwargs["view"]
    [button] = [i for i in view.walk_children() if isinstance(i, EditSanctionButton)]
    assert (button.action, button.user_id) == (name, world.target.id)
    assert button.reference == (None if name == "kick" else "A7F2K9")
    assert len(button.custom_id) <= 100


def test_a_reason_typed_after_a_mention_of_the_bot_is_used(moderation):
    from utils.sanction_edit_views import EditSanctionButton

    world = moderation
    say(world, f"<@{world.bot.user.id}> kick {world.target.mention} pub en mp")
    assert world.target.kick.await_args.kwargs["reason"].endswith(": pub en mp")
    view = world.channel.sent[-1].kwargs["view"]
    assert not any(isinstance(i, EditSanctionButton) for i in view.walk_children())


def test_the_slash_sanction_still_opens_the_form(moderation):
    world = moderation
    with patch("cogs.moderation_commands._ai_reason_safe", AsyncMock(return_value=None)):
        click = run(slash(world, "ban", user=world.target, duration="7j", incognito=False))
    world.guild.ban.assert_not_awaited()
    modal = click.response.send_modal.await_args.args[0]
    assert modal.duration_label.component.default == "7d"


def test_sanction_refusals_are_the_same(moderation):
    world = moderation
    world.target.top_role = 20
    say(world, f"!ban {world.target.mention} spam")
    world.guild.ban.assert_not_awaited()
    assert "highest role" in answer(world.channel)
    say(world, f"!ban {world.mod.mention} spam", author=world.target)
    assert isinstance(world.bot.errors[-1], permissions.MissingPermissions)


def test_clear_deletes_above_its_own_line(moderation):
    world, seen = moderation, {}

    async def history(limit, before, oldest_first):
        seen["before"] = before
        for item in ():
            yield item

    world.channel.history = history
    _, message = say(world, "!purge 10")
    assert world.bot.errors == [] and seen["before"] is message
    message.delete.assert_awaited_once()


# --------------------------------------------------------------------------- #
# Every command of the bot
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def full():
    bot = run(load(FakeBot(active={"tickets", "levels", "economy", "altguard"}), *COGS))
    guild = make_guild(bot)
    return SimpleNamespace(bot=bot, guild=guild, channel=make_channel(guild))


def test_the_catalogue_is_every_command(full):
    entries = catalogue.entries(full.bot)
    names = [e.name for e in entries]
    assert len(names) == len(set(names)) and len(names) > 75
    assert {"ban", "ticket close", "leaderboard", "interserver report", "altguard verify",
            "help"} <= set(names)
    assert {e.name for e in entries if not e.surfaces.text} == {"webhook", "testerror"}
    assert {e.name for e in entries if not e.surfaces.slash} == {
        "unban", "unmute", "unwarn", "caselist", "note", "proof", "delproof"}


def test_every_command_is_reachable_by_its_names(full):
    for entry in catalogue.entries(full.bot):
        if not entry.surfaces.text:
            assert catalogue.resolve(full.bot, entry.name.split(), "en-US") is None
            continue
        for locale in ("en-US", *catalogue.TEXT_LOCALES):
            for name in (entry.name, entry.localized_name(locale)):
                match = catalogue.resolve(full.bot, name.split(), locale)
                found = match and match.entry
                # A translated name may be another command's own name: that one wins.
                if found is None or found.name != entry.name:
                    assert name != entry.name and found is not None, (name, locale)


def test_no_alias_shadows_a_command(full):
    entries = [e for e in catalogue.entries(full.bot) if e.command.parent is None]
    names = {e.name for e in entries}
    aliases = [a for e in entries for a in e.surfaces.aliases]
    assert not names & set(aliases) and len(aliases) == len(set(aliases))


@pytest.mark.parametrize("locale", LOCALES)
def test_every_command_has_a_syntax_and_a_category(full, locale):
    from utils.help_views import category_name
    for entry in catalogue.entries(full.bot):
        assert syntax(entry, "!", locale).startswith(f"!{entry.name}")
        assert entry.category != catalogue.OTHER or entry.name == "testerror", \
            f"{entry.name}: declare HELP_CATEGORY"
        assert not category_name(entry.category, locale).startswith("[")
        plan = Plan.of(entry)
        placed = [*plan.typed, *plan.named, *plan.files, *([plan.rest] if plan.rest else [])]
        assert sorted(p.name for p in placed) == sorted(p.name for p in entry.parameters)
        assert all(not p.required for p in plan.named), entry.name


def test_syntax_lines(full):
    lines = {e.name: syntax(e, "!", "fr") for e in catalogue.entries(full.bot)}
    assert lines["ban"] == "!ban <utilisateur> [durée] [raison…]"
    assert lines["clear"] == "!clear <nombre> [membre] [bots|liens|pièces jointes]"
    assert lines["translate"] == "!translate [vers:…] <texte…>"
    assert lines["reminder-add"].startswith("!reminder-add")


def test_inactive_modules_have_no_command(full):
    member = make_member(full.guild)
    full.bot.module_manager.active -= {"tickets"}
    try:
        assert run(full.bot.text_commands.handle(
            make_message(member, full.channel, "!ticket close"))) is False
    finally:
        full.bot.module_manager.active |= {"tickets"}


def test_a_group_alone_lists_its_subcommands(full):
    member = make_member(full.guild)
    assert run(full.bot.text_commands.handle(make_message(member, full.channel, "!ticket")))
    assert "`!ticket close" in answer(full.channel)


def test_legacy_prefix_commands_keep_their_names(full):
    import ast
    from pathlib import Path
    legacy = set()
    for path in Path("cogs").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "commands.command":
                for keyword in node.keywords:
                    if keyword.arg in ("name", "aliases"):
                        value = ast.literal_eval(keyword.value)
                        legacy.update([value] if isinstance(value, str) else value)
    assert legacy
    for name in legacy:
        assert catalogue.resolve(full.bot, [name], "fr") is None, name


# --------------------------------------------------------------------------- #
# QA 4: /help
# --------------------------------------------------------------------------- #

def help_card(full, member, line="!help"):
    channel = make_channel(full.guild)
    full.bot.errors.clear()
    full.bot.errors.clear()
    full.bot.text_commands._recent.clear()
    assert run(full.bot.text_commands.handle(make_message(member, channel, line)))
    assert not [e for e in full.bot.errors if isinstance(e, app_commands.CommandInvokeError)
                and not hasattr(e.original, "render")], full.bot.errors
    return channel.sent[-1].kwargs["view"]


def test_help_lists_what_the_member_can_use(full):
    member, mod = make_member(full.guild), make_member(full.guild, permissions=MODS)
    mine, theirs = texts(help_card(full, member)), texts(help_card(full, mod, "!aide"))
    assert "`avatar`" in mine and "`ticket`" in mine and "`/webhook`" in mine
    assert "`ban`" not in mine and "`ban`" in theirs
    assert "testerror" in theirs  # only because no staff server list is loaded here
    full.bot.module_manager.active.discard("levels")
    try:
        assert "`level`" in mine and "`level`" not in texts(help_card(full, member))
    finally:
        full.bot.module_manager.active.add("levels")


def test_help_follows_a_new_command_by_itself(full):
    member = make_member(full.guild)
    assert "greet" not in texts(help_card(full, member))
    cog = Sample()
    full.bot._BotBase__cogs["Sample"] = cog
    try:
        assert "`greet`" in texts(help_card(full, member))
    finally:
        del full.bot._BotBase__cogs["Sample"]


def test_staff_server_commands_are_hidden(full):
    command = full.bot.get_cog("DevTools").get_app_commands()[0]
    full.bot.staff_guild_commands.append(command)
    try:
        assert "testerror" not in {e.name for e in catalogue.entries(full.bot)}
    finally:
        full.bot.staff_guild_commands.clear()


def test_help_of_one_command(full):
    member = make_member(full.guild)
    for line in ("!help ban", "!help !ban", "!help /bannir"):
        card = texts(help_card(full, member, line))
        assert "`/ban <user> [duration] [reason] [incognito]`" in card, line
        assert "`!ban <user> [duration] [reason…]`" in card
        assert "`!bannir`" in card and "Ban members" in card
    assert "`!ticket close [reason…]`" in texts(help_card(full, member, "!help ticket close"))
    assert "`ticket close`" in texts(help_card(full, member, "!help ticket"))
    assert "`/webhook" in texts(help_card(full, member, "!help webhook"))
    assert "!webhook" not in texts(help_card(full, member, "!help webhook"))
    assert "`nope`" in texts(help_card(full, member, "!help nope"))


@pytest.mark.parametrize("locale", LOCALES)
def test_help_cards_fit_in_a_message(full, locale):
    from utils.help_views import HOME, HelpContext, HelpListView, build_command_card
    boss = make_member(full.guild, permissions=discord.Permissions.all())
    ix = interaction_for(SimpleNamespace(bot=full.bot, mod=boss, channel=full.channel))
    with patch.object(i18n, "get_user_locale", return_value=locale):
        context = run(HelpContext.from_interaction(ix, public=True))
    views = [HelpListView(context, c) for c in (HOME, *context.categories())]
    views += [build_command_card(context, e) for e in context.entries]
    for view in views:
        assert len(texts(view)) <= 4000 and "[text_commands" not in texts(view)
        view.to_components()


def test_the_help_menu_belongs_to_whoever_asked(full):
    from utils.errors import NotYours
    from utils.help_views import HelpCategorySelect
    member, other = make_member(full.guild), make_member(full.guild)
    menu = HelpCategorySelect(member.id)
    click = make_click(full.bot, other, full.channel)
    with patch("utils.help_views.report_component_error", AsyncMock()) as report:
        run(menu.callback(click))
        assert isinstance(report.await_args.args[1], NotYours)
        click = make_click(full.bot, member, full.channel)
        click.data = {"values": ["media"]}
        run(menu.callback(click))
        assert report.await_count == 1
    assert "`ocr`" in texts(click.edit_original_response.await_args.kwargs["view"])


# --------------------------------------------------------------------------- #
# Texts
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("locale", LOCALES)
def test_translations_are_complete(locale):
    reference = i18n._translations["en-US"]
    mine = i18n._translations[locale]

    def leaves(tree, path=()):
        for key, value in tree.items():
            yield from leaves(value, (*path, key)) if isinstance(value, dict) else [(*path, key)]

    for section in ("text_commands", "help"):
        assert set(leaves(reference[section])) == set(leaves(mine[section]))
    for key in ("command_not_found", "text_message_gone"):
        assert key in mine["errors"]["expected"]


# --------------------------------------------------------------------------- #
# QA 5: the prefix changes without a restart
# --------------------------------------------------------------------------- #

@pytest.fixture
def prefixes():
    """The prefix methods of the real bot on a bare object."""
    from bot import ModdyBot
    stored = {"mode": "custom", "prefix": "?"}
    bot = SimpleNamespace(prefix_cache={}, user=SimpleNamespace(id=1, display_name="Moddy"),
                          stored=stored)
    bot.db = SimpleNamespace(get_guild=AsyncMock(
        side_effect=lambda _: {"data": {"settings": {"text_commands": dict(stored)}}}))
    for name in ("guild_prefix", "text_setting", "_read_text_setting", "_drop_cached_prefix",
                 "get_prefix", "_handle_bot_event"):
        setattr(bot, name, getattr(ModdyBot, name).__get__(bot))
    return bot


def test_prefix_change_is_applied_on_the_event(prefixes):
    async def scenario():
        assert await prefixes.guild_prefix(5) == "?"
        prefixes.stored["prefix"] = "$"
        assert await prefixes.guild_prefix(5) == "?"
        await prefixes._handle_bot_event({"type": "prefix_updated", "guild_id": "5"})
        assert await prefixes.guild_prefix(5) == "$"
        await prefixes._handle_bot_event({"type": "prefix_updated"})  # malformed: ignored
        assert (await prefixes.get_prefix(SimpleNamespace(guild=None))) == ["<@1> ", "<@!1> "]

    run(scenario())
    assert prefixes.db.get_guild.await_count == 2


@pytest.mark.parametrize("mode, shown, listed", [
    (None, "@Moddy ", 2), ("mention", "@Moddy ", 2), ("custom", "?", 3), ("disabled", "/", 2),
])
def test_the_three_modes(prefixes, mode, shown, listed):
    prefixes.stored["mode"] = mode
    message = SimpleNamespace(guild=SimpleNamespace(id=5))
    assert run(prefixes.guild_prefix(5)) == shown
    assert len(run(prefixes.get_prefix(message))) == listed


@pytest.mark.parametrize("bad", ["", " ", "a b", "x" * 11, "/", "<@1>", None, 3])
def test_an_unusable_prefix_falls_back_to_the_mention(prefixes, bad):
    prefixes.stored["prefix"] = bad
    assert run(prefixes.guild_prefix(5)) == "@Moddy "


def test_a_database_failure_is_not_remembered_as_the_prefix(prefixes):
    async def scenario():
        good = prefixes.db.get_guild
        prefixes.db.get_guild = AsyncMock(side_effect=RuntimeError("down"))
        assert await prefixes.guild_prefix(5) == "@Moddy "
        prefixes.db.get_guild = good
        entry = prefixes.prefix_cache[5][0]
        prefixes.prefix_cache[5] = (entry, 0)  # the short retry delay is over
        assert await prefixes.guild_prefix(5) == "?"

    run(scenario())


def test_disabled_text_commands_stay_silent(world):
    world.bot.disabled = True
    assert say(world, "!text-one")[0] is False
    assert say(world, f"<@{world.guild.me.id}> text-one")[0] is False
    assert Sample.calls == [] and world.channel.sent == []


# --------------------------------------------------------------------------- #
# What landed on main after the adapter
# --------------------------------------------------------------------------- #

def _modmail_cog(bot):
    from cogs.modmail import Modmail

    bot.modmail = MagicMock(on_member_message=AsyncMock(), on_staff_message=AsyncMock())
    bot.tickets = MagicMock()
    bot.tickets.is_open_ticket_channel.return_value = True
    bot.db = MagicMock()
    bot.is_developer = lambda user_id: False
    cog = Modmail(bot)
    cog._ignored = lambda message: False
    return cog


@pytest.mark.parametrize("content,relayed", [
    ("hello there", True), ("!unknown thing", True), ("!text-one", False), ("!t1", False),
])
def test_a_typed_command_is_not_relayed_by_the_modmail(world, content, relayed):
    cog = _modmail_cog(world.bot)
    run(cog.on_message(make_message(world.mod, world.channel, content)))
    assert cog.service.on_staff_message.await_count == int(relayed)


def test_a_staff_server_has_the_commands_of_the_module_it_hosts(full):
    entry = next(e for e in catalogue.entries(full.bot) if e.name == "ticket close")
    full.bot.module_manager.active.discard("tickets")
    assert not run(catalogue.available(full.bot, entry, GUILD))
    full.bot.module_manager.hosts["tickets"] = {GUILD}
    assert run(catalogue.available(full.bot, entry, GUILD))


@pytest.mark.parametrize("line", ["!backup", "!mass ban <@800000000000000001>"])
def test_slow_private_commands_wait_for_the_click_before_working(full, line):
    author = make_member(full.guild, position=20, permissions=discord.Permissions.all())
    channel = make_channel(full.guild)
    full.bot.errors.clear()
    with patch("cogs.server_backups.home", AsyncMock()) as home, \
            patch("cogs.mass_actions.prepare", AsyncMock()) as prepare, \
            patch("cogs.mass_actions.static_refusal", return_value=None):
        say(full, line, author=author, channel=channel)
    assert not home.await_count and not prepare.await_count
    assert full.bot.errors == []
    assert len(channel.sent) == 1 and open_button(channel)


@pytest.mark.parametrize("typed,value", [
    ("billing", "p1:c2"), ("Help › Support", "p1:c1"), ("p1:c1", "p1:c1"), ("nothing", None),
])
def test_ticket_move_takes_a_category_name(typed, value):
    from cogs import tickets

    choices = [app_commands.Choice(name="Help › Support", value="p1:c1"),
               app_commands.Choice(name="Help › Billing", value="p1:c2")]

    async def autocomplete(interaction, current):
        return [c for c in choices if current.lower() in c.name.lower()]

    service = MagicMock(move_ticket=AsyncMock())
    with patch.object(tickets, "_category_autocomplete", autocomplete), \
            patch.object(tickets, "_service_and_ticket",
                         AsyncMock(return_value=(service, None, None, None))), \
            patch.object(tickets, "send_success", AsyncMock()), \
            patch.object(tickets, "send_error", AsyncMock()):
        interaction = MagicMock(spec=discord.Interaction, locale="en-US")
        interaction.user = MagicMock(id=1)
        run(tickets.ticket_move.callback(interaction, typed))
    if value is None:
        service.move_ticket.assert_not_awaited()
    else:
        assert service.move_ticket.await_args.args[2:] == tuple(value.split(":"))
