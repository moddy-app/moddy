"""The fake Discord, the washing machine and the whiteboard
(docs/guides/WASHING_MACHINE.md, docs/guides/WHITEBOARD.md).

Whatever starts the real bot runs in its own process: the fake Discord replaces
the network and the clock. Those tests need PostgreSQL's ``initdb``.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from devtools.board.render import same
from devtools.fakediscord import rules
from devtools.fakediscord.clock import JumpingLoop
from devtools.fakediscord.permissions import P, channel_permissions, guild_permissions

ROOT = Path(__file__).resolve().parents[1]
needs_postgres = pytest.mark.skipif(
    not shutil.which("initdb") and not list(Path("/usr/lib/postgresql").glob("*/bin/initdb")),
    reason="PostgreSQL is not installed")


def _run(*command: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *command], cwd=ROOT, capture_output=True, text=True, timeout=240)


# -- rules ------------------------------------------------------------------- #

def _text(content: str) -> dict:
    return {"components": [{"type": 10, "content": content}], "flags": 1 << 15}


def test_a_correct_message_has_no_problem():
    assert rules.message_problems(_text("Hello")) == []


@pytest.mark.parametrize("data", [
    _text(""), _text("x" * 4001), {"components": [{"type": 10, "content": "x"}] * 41, "flags": 1 << 15},
    {"content": "x" * 2001},
    {"components": [{"type": 1, "components": [{"type": 2, "style": 1, "label": "x" * 81, "custom_id": "a"}]}]},
])
def test_what_discord_refuses_is_a_problem(data):
    assert rules.message_problems(data)


@pytest.mark.parametrize("text, leftover", [
    ("Welcome {user}", True), ("By None", True), ("None", False), ("Write `{user}`", False),
    ("All good", False)])
def test_text_leftovers(text, leftover):
    assert bool(rules.text_problems(_text(text))) is leftover


# -- permissions --------------------------------------------------------------- #

def test_channel_overwrites_follow_the_order_of_discord():
    guild = {"id": "1", "owner_id": "9", "roles": [
        {"id": "1", "permissions": str(P["view_channel"] | P["send_messages"])},
        {"id": "2", "permissions": "0"}]}
    member = {"user": {"id": "5"}, "roles": ["2"]}
    channel = {"type": 0, "permission_overwrites": [
        {"id": "1", "type": 0, "allow": "0", "deny": str(P["send_messages"])},
        {"id": "2", "type": 0, "allow": str(P["send_messages"]), "deny": "0"}]}
    assert channel_permissions(guild, channel, member) & P["send_messages"]
    assert not channel_permissions(guild, channel, {**member, "roles": []}) & P["send_messages"]
    assert guild_permissions(guild, {"user": {"id": "9"}, "roles": []}) & P["administrator"]


# -- clock ----------------------------------------------------------------------- #

def test_an_hour_costs_nothing_and_the_clock_is_given_back():
    real = time.monotonic
    began = real()
    loop = JumpingLoop()
    try:
        before = time.monotonic()
        loop.run_until_complete(asyncio.sleep(3600))
        assert time.monotonic() - before >= 3600
    finally:
        loop.close()
    assert time.monotonic is real and real() - began < 5


# -- board -------------------------------------------------------------------------- #

def test_ids_and_dates_do_not_make_a_new_version():
    first = {"content": "<@123456789012345678> <t:1700000000:R>", "custom_id": "a" * 32}
    second = {"content": "<@876543210987654321> <t:1800000000:R>", "custom_id": "b" * 32}
    assert same(first) == same(second)
    assert same(first) != same({**second, "content": "else"})


@needs_postgres
def test_the_tickets_board_has_no_problem():
    done = _run("-m", "devtools.board", "tickets", "--check")
    assert done.returncode == 0, done.stdout + done.stderr


# -- machine -------------------------------------------------------------------------- #

@needs_postgres
def test_the_machine_finds_a_button_that_does_nothing(tmp_path):
    """The counter-check: a bot broken on purpose must not come out clean."""
    script = tmp_path / "broken.py"
    script.write_text(f"""
import json, sys
sys.path.insert(0, {str(ROOT)!r})
from devtools.wash.__main__ import _parser, _wash_one, run
run.prepare()
from modules.configs import tickets_config
async def nothing(self, interaction):
    await interaction.response.defer()
tickets_config.TicketsConfigView.on_add = nothing
result = _wash_one(_parser().parse_args(["tickets", "--seed", "3", "--steps", "200"]))
open({str(tmp_path / "out.json")!r}, "w").write(json.dumps(result))
""")
    done = _run(str(script))
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads((tmp_path / "out.json").read_text())
    assert result["pressed"]
    assert "silent click" in {fault["kind"] for fault in result["faults"]}
