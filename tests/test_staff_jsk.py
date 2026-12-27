"""d.jsk: the code of a message is read whatever the way it was pasted."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from staff.commands.dev import jsk

LOOP = "for i in range(2):\n    if i:\n        print('ok', i)"
BOT = SimpleNamespace(db=None)


@pytest.mark.parametrize("text", [
    LOOP,
    "\n" + LOOP,
    f"```py\n{LOOP}\n```",
    f"\n```python\n{LOOP}\n```",
    f"```Py\n{LOOP}\n```",
    f"```\n{LOOP}\n```",
    f"```py\n{LOOP}\n```\nthanks",
    f"````\n{LOOP}\n````",
    f"````\n@Moddy d.jsk ```py\n{LOOP}\n```\n````",       # the whole command, pasted
    f"@Moddy d.jsk {LOOP}",
    f"```py\n{LOOP}",                                      # never closed
    "\n" + "\n".join("    " + line for line in LOOP.split("\n")),
    LOOP.replace("    ", "\xa0" * 4),
    LOOP.replace("\n", "\r\n"),
])
async def test_every_way_to_paste_code(text):
    message = SimpleNamespace(content=f"<@42> d.jsk {text}", attachments=[])
    code = await jsk.message_code(message)
    assert code == LOOP
    view = await jsk._run_code(BOT, code, author=None, channel=None, guild=None, message=message, locale="en-US")
    assert "ok 1" in _text(view)


@pytest.mark.parametrize("text, code", [
    ("```py print(1)```", "print(1)"), ("`print(1)`", "print(1)"), ("```py = 1```", "py = 1"),
    ("print('```')", "print('```')"), ("pyx = 1", "pyx = 1"), ("```py\n```", ""), ("", "")])
def test_small_cases(text, code):
    assert jsk.extract_code(text) == code


def _file(content, name="message.txt"):
    return SimpleNamespace(filename=name, size=len(content), read=AsyncMock(return_value=content.encode()))


async def test_a_long_code_can_be_an_attached_file():
    message = SimpleNamespace(content="<@!42> d.eval", attachments=[_file("x", "a.png"), _file(LOOP * 100)])
    assert await jsk.message_code(message) == LOOP * 100


async def test_a_failure_is_shown_and_logged_without_the_code(caplog):
    view = await jsk._run_code(BOT, "secret_token", author=None, channel=None, guild=None,
                               message=None, locale="en-US")
    assert "NameError" in _text(view)
    assert "NameError" in caplog.text and "secret_token" not in caplog.text


async def test_the_modal_answers_before_running():
    order = []
    modal = jsk.JskModal(BOT, ephemeral=True, locale="en-US")
    modal.code_input._value = "print(1)"
    interaction = SimpleNamespace(
        user=None, channel=None, guild=None,
        response=SimpleNamespace(defer=AsyncMock(side_effect=lambda **_: order.append("defer"))),
        followup=SimpleNamespace(send=AsyncMock(side_effect=lambda **_: order.append("send"))))
    await modal.on_submit(interaction)
    assert order == ["defer", "send"]


def _text(view):
    return "\n".join(c.content for c in view.walk_children() if hasattr(c, "content"))
