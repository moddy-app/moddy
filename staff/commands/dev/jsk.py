"""`/dev jsk` — evaluate Python code in the bot's runtime.

Slash opens a Modal V2 with a paragraph code field (multiline-friendly). A
message command runs the code of the message (bare, in backticks, in a code block)
or of its attached text file, or surfaces a button that opens the same modal when
there is no code.
"""

import contextlib
import io
import logging
import re
import textwrap
import traceback
from datetime import datetime, timezone

import discord
from discord import ui

from staff.framework import StaffCommand, staff_command, design, CommandType
from utils import emojis
from utils.i18n import t
from cogs.error_handler import BaseModal


logger = logging.getLogger("moddy.staff.jsk")

MAX_FILE_BYTES = 200_000

#: ``@Moddy d.jsk`` in front of the code: the real one, or one pasted along with it.
_COMMAND = re.compile(r"\s*(?:<@!?\d+>|@[^\n]{1,40}?)\s*d\.(?:jsk|eval)(?!\w)", re.IGNORECASE)
#: The language of a code block, alone on its line or right before the code.
_LANGUAGE = re.compile(r"(?:python|py)3?(?:[ \t]*\n|[ \t]+(?=[\w'\"(\[{@#]))", re.IGNORECASE)


def extract_code(text: str) -> str:
    """The code in ``text``, without the command, the backticks and the common indentation."""
    text = text.replace("\r\n", "\n")
    while True:
        before = text
        command = _COMMAND.match(text)
        if command:
            text = text[command.end():].lstrip(" \t")      # the space before the code is not indentation
        ticks = re.match(r"\s*(`+)", text)
        if ticks:
            fence = ticks.group(1)
            inside = text[ticks.end():]
            end = inside.rfind(fence)       # whatever follows the block is not code
            text = inside if end < 0 else inside[:end]
            if len(fence) >= 3:
                text = _LANGUAGE.sub("", text, count=1) if _LANGUAGE.match(text) else text
        if text == before:
            break
    # Copied from a web page, an indentation can be made of non-breaking spaces.
    text = re.sub(r"^[ \t\xa0]+", lambda m: m.group().replace("\xa0", " "), text, flags=re.MULTILINE)
    return textwrap.dedent(re.sub(r"\A(?:[ \t]*\n)+", "", text)).strip()


async def message_code(message) -> str:
    """The code of a ``d.jsk`` message: its text, else its attached text file."""
    code = extract_code(message.content)
    if code:
        return code
    for attachment in message.attachments:
        if attachment.filename.lower().endswith((".py", ".txt")) and attachment.size <= MAX_FILE_BYTES:
            return extract_code((await attachment.read()).decode("utf-8", errors="replace"))
    return ""


def _shown(code: str) -> str:
    """The start of the code, in a block its own backticks cannot close."""
    cut = code[:400] + ("\n…" if len(code) > 400 else "")
    return "```python\n" + cut.replace("```", "`\u200b`\u200b`") + "\n```"


async def _run_code(bot, code: str, *, author, channel, guild, message, locale: str):
    """Execute ``code`` and return a result panel."""
    code = extract_code(code)

    env = {
        "bot": bot, "message": message, "channel": channel, "author": author,
        "guild": guild, "db": bot.db, "discord": discord,
        "datetime": datetime, "timezone": timezone,
        "asyncio": __import__("asyncio"),
    }

    to_compile = f"async def _func():\n{textwrap.indent(code, '  ')}"
    try:
        exec(to_compile, env)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            result = await env["_func"]()
        output = stdout.getvalue()
        if result is not None:
            output += f"\n{result!r}"
        if not output:
            output = t("staff.dev.jsk.no_output", locale=locale)
        if len(output) > 1800:
            output = output[:1800] + "\n… (truncated)"
        return design.success(
            t("staff.dev.jsk.done_title", locale=locale),
            _shown(code),
            fields=[{"name": t("staff.dev.jsk.output", locale=locale), "value": f"```python\n{output}\n```"}],
        )
    except Exception as exc:
        # The code may hold secrets: only the kind of error is logged.
        logger.warning("d.jsk code failed: %s", type(exc).__name__,
                       extra={"code_length": len(code), "from_message": message is not None})
        tb = traceback.format_exc()
        return design.error(
            t("staff.dev.jsk.fail_title", locale=locale),
            _shown(code),
            fields=[{"name": t("staff.dev.error_label", locale=locale), "value": f"```python\n{tb[-1500:]}\n```"}],
        )


class JskModal(BaseModal):
    """Modal V2 prompt collecting Python code to evaluate."""

    def __init__(self, bot, *, ephemeral: bool, locale: str,
                 channel=None, guild=None, message=None):
        super().__init__(title=t("staff.dev.jsk.modal_title", locale=locale)[:45])
        self.bot = bot
        self.ephemeral = ephemeral
        self.locale = locale
        self._channel = channel
        self._guild = guild
        self._message = message

        self.code_input = ui.TextInput(style=discord.TextStyle.paragraph, max_length=4000)
        self.add_item(ui.Label(
            text=t("staff.dev.jsk.modal_label", locale=locale)[:45],
            description=t("staff.dev.jsk.modal_hint", locale=locale)[:100],
            component=self.code_input,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        # Acknowledged first: the code may well run for more than 3 seconds.
        await interaction.response.defer(ephemeral=self.ephemeral, thinking=True)
        view = await _run_code(
            self.bot, self.code_input.value,
            author=interaction.user,
            channel=self._channel or interaction.channel,
            guild=self._guild or interaction.guild,
            message=self._message,
            locale=self.locale,
        )
        await interaction.followup.send(view=view, ephemeral=self.ephemeral)


@staff_command
class JskCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "eval"
    aliases = ("jsk",)
    description = "Evaluate Python code in the bot runtime."
    sensitive = True

    async def execute(self, ctx):
        # Message command with code -> run directly. Read from the whole message:
        # the parsed arguments have lost the indentation of the first line.
        code = "" if ctx.is_slash else await message_code(ctx.message)
        if code:
            view = await _run_code(
                ctx.bot, code,
                author=ctx.author, channel=ctx.channel, guild=ctx.guild,
                message=ctx.message, locale=ctx.locale,
            )
            await ctx.send(view=view)
            return

        # Otherwise open the modal (slash) or a button that opens it (message).
        def factory():
            return JskModal(
                ctx.bot, ephemeral=ctx.incognito, locale=ctx.locale,
                channel=ctx.channel, guild=ctx.guild, message=ctx.message,
            )

        await ctx.open_modal(
            factory,
            label=t("staff.dev.jsk.open_button", locale=ctx.locale),
            emoji=emojis.CODE,
            prompt_title=t("staff.dev.jsk.modal_title", locale=ctx.locale),
            prompt_description=t("staff.dev.jsk.modal_hint", locale=ctx.locale),
        )
