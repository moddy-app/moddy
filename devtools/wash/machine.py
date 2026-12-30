"""One wash: a seed, a module, random people, and the checks after each step."""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import random
import re
from typing import Any, Dict, List, Optional

from devtools.fakediscord import network, people, rules, run, world
from devtools.fakediscord.permissions import P
from devtools.fakediscord.server import APP, CATEGORY, FORUM, THREADS, Exchange, Refused, forget_role
from devtools.fakediscord.world import GUILD, NEIGHBOUR, PEOPLE

from .faults import Fault, Listener
from .setups import setup_of

#: Weight of each thing that can happen in a step.
STEPS = {"press": 58, "command": 12, "settings": 6, "talk": 7, "react": 1, "double": 4, "crowd": 3,
         "role": 2, "take_permission": 2, "give_back": 3, "delete_role": 0.4, "delete_channel": 1,
         "delete_message": 1.5, "leave": 1, "join": 2, "close_dms": 0.7, "restart": 1.5,
         "discord_down": 1, "slow": 1, "database_down": 1, "wait": 2}


#: The list of /config (cogs/config.py).
MODULE_LIST = "moddy:config:main:module_select"
#: Every view that survives a restart names its controls ``moddy:…``. The others are
#: the deliberate exclusions of docs/guides/PERSISTENT_VIEWS.md.
_TEMPORARY = re.compile(r"(?!moddy:).*", re.S)


class Machine:
    def __init__(self, postgres, module: str, seed: int, steps: int, *, only: str | None = None,
                 verbose: bool = False) -> None:
        self.postgres, self.module, self.seed, self.steps = postgres, module, seed, steps
        self.rng, self.setup = random.Random(seed), setup_of(module)
        self.only, self.verbose = only, verbose
        self.faults: Dict[str, Fault] = {}
        self.history: List[str] = []
        self.step, self.bot, self.d = 0, None, None
        self.trouble_until = -1.0
        self.pending: List[Exchange] = []
        self.taken: Dict[str, str] = {}      # role -> its permissions before they were taken
        self.pressed: set = set()            # every control used, for the summary
        self.seen: set = set()
        self.base = f"wash_{seed}"

    # -- bookkeeping -------------------------------------------------------- #

    def now(self) -> float:
        return asyncio.get_running_loop().time()

    def in_trouble(self) -> bool:
        return self.now() < self.trouble_until + 20

    def note(self, line: str) -> None:
        self.history.append(f"{self.step:>4}  {line}")
        if self.verbose:
            print(self.history[-1], flush=True)

    def fault(self, kind: str, title: str, detail: str = "") -> None:
        found = Fault(kind, title, detail, self.history[-14:], self.seed, self.step)
        known = self.faults.setdefault(found.signature, found)
        if known is not found:
            known.count += 1
        elif self.verbose:
            print(f"      !! {kind}: {title}", flush=True)

    def pick(self, items):
        return self.rng.choice(list(items))

    def here(self, *kinds: int) -> List[Dict]:
        return [c for c in self.d.channels.values() if c["guild_id"] == GUILD
                and c["type"] not in (CATEGORY, FORUM) and (not kinds or c["type"] in kinds)]

    def present(self) -> List[str]:
        return [u for u in PEOPLE if u in self.d.members[GUILD]]

    # -- the wash ----------------------------------------------------------- #

    async def wash(self, template: str) -> "Machine":
        random.seed(self.seed)
        self.url = await self.postgres.create(self.base, template=template)
        self.d = world.build(asyncio.get_running_loop())
        network.connect(self.d)
        self.d.trouble = self._trouble
        self.bot = await run.start(self.d, self.url)
        self._watch_dead()
        listener = Listener(self)
        logging.getLogger().addHandler(listener)
        try:
            await self._configure()
            await asyncio.sleep(3)
            self.neighbour = self._neighbour()
            names, weights = zip(*STEPS.items())
            for self.step in range(1, self.steps + 1):
                name = self.only or self.rng.choices(names, weights)[0]
                await self._one(name)
            await self._calm()
        finally:
            logging.getLogger().removeHandler(listener)
            await run.stop(self.d, self.bot)
            network.connect(None)
            await self.postgres.drop(self.base)
        if self.d.unknown_routes:
            self.fault("the machine is incomplete", "routes missing from the fake Discord: "
                       + ", ".join(sorted(self.d.unknown_routes)))
        return self

    async def _configure(self) -> None:
        config = self.setup.config()
        if config:
            done, why = await self.bot.module_manager.save_module_config(GUILD_INT, self.module, config)
            if not done:
                raise SystemExit(f"The setup of {self.module} is refused: {why}")
            instance = await self.bot.module_manager.get_module_instance(GUILD_INT, self.module)
            if instance is not None:
                await instance.after_config_change({})

    async def _one(self, name: str) -> None:
        before = await self._config()
        started = len(self.d.calls)
        self.actors: List[Exchange] = []
        try:
            await getattr(self, f"_{name}")()
        except LookupError as nothing:
            if self.verbose:
                self.note(f"({name}: {nothing})")
            return
        if not self.actors:
            await asyncio.sleep(self.rng.uniform(0.2, 2))
            return
        await self._settle(started)
        self._check_answers(started)
        await self._check_rights(before)
        for exchange in list(self.actors):
            if exchange.modal and self.rng.random() < 0.88:
                await self._form(exchange)

    async def _form(self, exchange: Exchange) -> None:
        before, started = await self._config(), len(self.d.calls)
        await asyncio.sleep(self.rng.uniform(0.5, 20))
        if exchange.user_id not in self.d.members[GUILD] or exchange.channel_id not in self.d.channels:
            return
        self.actors = [self._did(people.submit(self.d, exchange,
                                               people.answers(self.d, self.rng, exchange)))]
        await self._settle(started)
        self._check_answers(started)
        await self._check_rights(before)

    def _did(self, exchange: Exchange) -> Exchange:
        where = self.d.channels[exchange.channel_id]["name"] or "DM"
        self.note(f"{PEOPLE[exchange.user_id]} in #{where}: {exchange.label[:110]}")
        exchange.excused = self.in_trouble() or self.d.bot is None
        self.pending.append(exchange)
        return exchange

    def _watch_dead(self) -> None:
        """Know which clicks nobody listened to: the guard answers them itself."""
        from utils import interaction_guard
        self.dead: set = set()
        notice = getattr(interaction_guard._send_inactive_notice, "real",
                         interaction_guard._send_inactive_notice)

        async def watched(interaction):
            self.dead.add(str(interaction.id))
            return await notice(interaction)
        watched.real = notice
        interaction_guard._send_inactive_notice = watched

    async def _settle(self, started: int) -> None:
        """Wait until everybody has an answer and the bot is quiet, 6 s at most."""
        quiet, last = 0, -1
        for _ in range(24):
            await asyncio.sleep(0.25)
            answered = all(e.answered_at is not None and not e.waiting for e in self.actors)
            quiet = quiet + 1 if answered and len(self.d.calls) == last else 0
            last = len(self.d.calls)
            if quiet >= 3:
                break

    # -- the checks --------------------------------------------------------- #

    def _check_answers(self, started: int) -> None:
        excused = self.in_trouble()
        calls = self.d.calls[started:]
        if not excused:
            sent = [c for c in calls if c.method == "POST" and c.path.endswith("/messages")
                    or c.method == "POST" and c.path.startswith("/webhooks/")]
            if len(sent) > 12:
                self.fault("too many messages", f"{len(sent)} messages for {self.actors[0].label}")
        for exchange in self.actors:
            gone = exchange.channel_id not in self.d.channels
            if exchange.excused or excused:
                continue
            if exchange.answered_at is None and not gone:
                self.fault("no answer", f"nothing within 3 seconds: {self._name(exchange)}")
            elif exchange.id in self.dead and not _TEMPORARY.fullmatch(
                    exchange.custom_id):
                self.fault("dead button", f"nobody listens to {self._name(exchange)}",
                           f"custom_id: {exchange.custom_id}")
            elif exchange.kind in (5, 6) and not exchange.shown and not gone and len(self.actors) == 1 \
                    and exchange.button and not any(
                        c.method != "GET" and not c.path.endswith("/callback") for c in calls):
                self.fault("silent click", f"nothing visible happens: {self._name(exchange)}",
                           f"custom_id: {exchange.custom_id}")
            for payload in exchange.shown:
                self._check_text(payload, exchange)
        for problem in self.d.refusals:
            self.fault("refused by Discord", problem)
        self.d.refusals.clear()
        now = self.now()
        for exchange in list(self.pending):
            if not exchange.waiting:
                self.pending.remove(exchange)
            elif now - exchange.at > 60:
                self.pending.remove(exchange)
                if not exchange.excused and exchange.channel_id in self.d.channels:
                    self.fault("thinking forever", self._name(exchange))
        if self._neighbour() != self.neighbour:
            self.neighbour = self._neighbour()
            self.fault("leak", "something changed on the neighbour server")

    @staticmethod
    def _name(exchange: Exchange) -> str:
        return exchange.label if exchange.type != 2 else exchange.label.split(" ")[0] + " " + \
            " ".join(w for w in exchange.label.split(" ")[1:3] if ":" not in w)

    def _check_text(self, payload: Dict, exchange: Exchange) -> None:
        self.seen.add(json.dumps([n.get("custom_id", n["type"]) for n in rules.walk(
            payload.get("components") or [])]))
        for problem in rules.text_problems(payload, typed=self._typed()):
            self.fault("text", f"{problem} after {self._name(exchange)}")

    def _typed(self) -> str:
        return " ".join(self.history[-40:]) + " ".join(people._WORDS) \
            + json.dumps(self.config or {}, ensure_ascii=False)

    async def _config(self) -> Any:
        """The stored config, without what the bot itself writes in it."""
        import asyncpg
        try:
            connection = await asyncpg.connect(self.url)
        except (OSError, asyncpg.PostgresError):
            return None
        try:
            raw = await connection.fetchval(
                "SELECT data->'modules'->$2 FROM guilds WHERE guild_id = $1", GUILD_INT, self.module)
            self.runs = await connection.fetch(
                "SELECT id, action_id, actor_id, channel_id FROM action_runs WHERE status = 'ok' "
                "AND id > $1 ORDER BY id", getattr(self, "last_run", 0))
        finally:
            await connection.close()
        self.config = json.loads(raw) if raw else None
        return _without(self.config, ("message_id",))

    async def _check_rights(self, before: Any) -> None:
        after = await self._config()
        actors = {e.user_id for e in self.actors}
        manage = [u for u in actors if self._has(u, "manage_guild")]
        if before != after and before is not None and not manage and not self.in_trouble():
            self.fault("rights", f"{'/'.join(PEOPLE[a] for a in actors)} changed the settings with "
                                 f"{self._name(self.actors[0])}")
        from actions.registry import get as get_action
        for row in self.runs:
            self.last_run = row["id"]
            spec, actor = get_action(row["action_id"]), str(row["actor_id"])
            if spec is None or actor not in self.d.members[GUILD]:
                continue
            channel = self.d.channels.get(str(row["channel_id"])) if spec.scope != "guild" else None
            for name in spec.member_perms:
                if not self._has(actor, name, channel):
                    self.fault("rights", f"{PEOPLE[actor]} ran {row['action_id']} without {name}")

    def _has(self, user_id: str, name: str, channel: Dict | None = None) -> bool:
        if user_id not in self.d.members[GUILD]:
            return True  # left meanwhile
        channel = channel or {"guild_id": GUILD, "type": 0, "permission_overwrites": [],
                              "parent_id": None}
        return bool(self.d.permissions(channel, user_id) & P.get(name, 0))

    def _neighbour(self) -> str:
        d = self.d
        rooms = {c["id"]: c for c in d.channels.values() if c["guild_id"] == NEIGHBOUR}
        return json.dumps([d.guilds[NEIGHBOUR], d.members[NEIGHBOUR], rooms,
                           {c: list(d.messages[c]) for c in rooms}], sort_keys=True)

    async def _calm(self) -> None:
        """Everything works again: the settings must open, and nobody still waits."""
        self.note("— calm —")
        self.step += 1
        await self._give_back()
        self.trouble_until, network.delay = -100, 0.08
        await asyncio.sleep(70)
        self.actors = []
        self._check_answers(len(self.d.calls))
        await self._open_settings(world.OWNER)
        await self._settle(0)
        self._check_answers(len(self.d.calls))
        if not self.actors[0].shown:
            self.fault("settings", f"/config no longer opens {self.module}")
        gc.collect()  # a task that failed alone says so when it is collected
        await asyncio.sleep(1)

    # -- what people do ------------------------------------------------------ #

    async def _open_settings(self, who: str) -> None:
        room = world.STAFF if world.STAFF in self.d.channels else self.pick(self.here(0))["id"]
        first = self._did(people.command(self.d, who, room, "config"))
        self.actors.append(first)
        await self._settle(0)
        for control in people.controls(first.shown[-1]) if first.shown else []:
            if control.custom_id == MODULE_LIST:
                self.actors.append(self._did(self._push(who, control, [self.module])))
                self.actors.reverse()

    async def _settings(self) -> None:
        await self._open_settings(self.pick([u for u in (world.OWNER, world.ADMIN)
                                             if u in self.present()] or self.present()))

    def _push(self, who: str, control: people.Control, values=None) -> Exchange:
        if values is None and control.kind in people.SELECTS:
            values = people.choose(self.d, self.rng, self.d.channels[control.message["channel_id"]]
                                   ["guild_id"], control.node)
            if control.custom_id == MODULE_LIST and self.rng.random() < 0.75:
                values = [self.module]  # the others are only passing by
        exchange = people.press(self.d, who, control, values)
        exchange.custom_id = control.custom_id
        exchange.button = control.kind not in people.SELECTS
        self.pressed.add(control.custom_id)
        return exchange

    def _target(self) -> tuple:
        """Somebody, and something to press among what they see: recent things first."""
        people_here = self.present()
        found = []
        for channel in self.d.channels.values():
            if channel["guild_id"] == NEIGHBOUR:
                continue
            for message in self.d.messages[channel["id"]].values():
                for control in people.controls(message):
                    found.append((int(message["id"]), control))
        if not found:
            raise LookupError("nothing to press")
        found.sort(key=lambda f: f[0])
        messages = sorted({f[0] for f in found})[-25:]
        index = min(int(self.rng.expovariate(0.3)), len(messages) - 1)
        message = messages[-1 - index]
        choice = [c for i, c in found if i == message]
        fresh = [c for c in choice if c.custom_id not in self.pressed]
        control = self.pick(fresh if fresh and self.rng.random() < 0.6 else choice)
        who = [u for u in people_here if people.sees(self.d, u, control.message)]
        if not who:
            raise LookupError("nobody sees it")
        return self.pick(who), control

    async def _press_step(self, times: int = 1) -> None:
        who, control = self._target()
        for _ in range(times):
            self.actors.append(self._did(self._push(who, control)))

    async def _press(self) -> None:
        await self._press_step()

    async def _double(self) -> None:
        await self._press_step(2)

    async def _crowd(self) -> None:
        for _ in range(3):
            await self._press_step()

    def _commands(self) -> List[tuple]:
        out = []
        for command in self.d.commands.get(GUILD, []) + self.d.commands.get("", []):
            if command["type"] == 1:
                out += _paths(command, command["name"], command)
        return out

    def _any_room(self) -> str:
        return world.GENERAL if world.GENERAL in self.d.channels else self.here(0)[0]["id"]

    async def _command(self) -> None:
        everything = self._commands()
        mine = [c for c in everything if c[0].split()[0] in self.setup.commands]
        if not mine and self.rng.random() < 0.7:
            return await self._settings()
        path, node, root = self.pick(mine if mine and self.rng.random() < 0.85 else everything)
        needed = int(root.get("default_member_permissions") or 0)
        who = [u for u in self.present() if not needed
               or self.d.permissions(self.d.channels[self._any_room()], u) & needed == needed
               or self._has(u, "administrator")]
        if not who:
            raise LookupError(f"nobody may type /{path}")
        who = self.pick(who)
        rooms = [c for c in self.here(0, *THREADS)
                 if self.d.permissions(c, who) & P["send_messages"]]
        if not rooms:
            raise LookupError("no channel to type in")
        room = rooms[-1 - min(int(self.rng.expovariate(0.4)), len(rooms) - 1)]
        options = {}
        for option in node.get("options") or []:
            if option.get("required") or self.rng.random() < 0.6:
                options[option["name"]] = self._option(option)
        self.actors.append(self._did(people.command(self.d, who, room["id"], path, **options)))

    def _option(self, option: Dict) -> Any:
        rng, kind = self.rng, option["type"]
        if option.get("choices"):
            return rng.choice(option["choices"])["value"]
        if kind == 3:
            if rng.random() < 0.3:
                return rng.choice([rng.choice(list(PEOPLE)), "c_help", "c_shop"])
            return people.text(rng, option.get("min_length") or 1, option.get("max_length") or 6000)
        if kind in (4, 10):
            low, high = option.get("min_value", -5), option.get("max_value", 1000)
            return rng.randint(int(low), int(high)) if kind == 4 else rng.uniform(low, high)
        if kind == 5:
            return rng.random() < 0.5
        if kind == 6:
            return rng.choice([*PEOPLE, APP])
        if kind == 11:
            return "picture.png"
        node = {7: people.CHANNEL, 8: people.ROLE, 9: people.MENTION}.get(kind)
        picked = people.choose(self.d, rng, GUILD, {
            "type": node, "channel_types": option.get("channel_types")})
        return picked[0] if picked else None

    async def _talk(self) -> None:
        who = self.pick(self.present())
        rooms = [c for c in self.here(0, *THREADS) if self.d.permissions(c, who) & P["send_messages"]]
        if self.rng.random() < 0.2:
            rooms = [self.d.dm(who)]
        if not rooms:
            raise LookupError("nowhere to talk")
        room = rooms[-1 - min(int(self.rng.expovariate(0.4)), len(rooms) - 1)]
        words = self.pick(self.setup.messages) if self.setup.messages and self.rng.random() < 0.5 \
            else people.text(self.rng, 1, 2000)
        self.note(f"{PEOPLE[who]} in #{room['name'] or 'DM'}: {words[:60]!r}")
        people.say(self.d, who, room["id"], words)

    async def _react(self) -> None:
        from devtools.fakediscord.server import react
        rooms = [c for c in self.here(0) if self.d.messages[c["id"]]]
        if not rooms:
            raise LookupError("no message")
        message = self.pick(self.d.messages[self.pick(rooms)["id"]].values())
        react(self.d, message, self.pick(self.present()), self.pick(("⭐", "👍")))

    # -- what happens to the server ------------------------------------------ #

    async def _role(self) -> None:
        who, role = self.pick(self.present()), self.pick(
            [world.ROLE_SUPPORT, world.ROLE_MOD, world.ROLE_VIP])
        member = self.d.members[GUILD][who]
        if not any(r["id"] == role for r in self.d.guilds[GUILD]["roles"]):
            raise LookupError("role gone")
        member["roles"] = [r for r in member["roles"] if r != role] if role in member["roles"] \
            else member["roles"] + [role]
        self.note(f"{PEOPLE[who]} gains or loses a role")
        self.d.update_member(GUILD, member)

    async def _take_permission(self) -> None:
        role = self.d.role(GUILD, world.ROLE_BOT)
        name = self.pick(("manage_channels", "manage_roles", "send_messages", "manage_webhooks",
                          "read_message_history", "view_channel", "manage_messages",
                          "create_private_threads", "attach_files", "moderate_members"))
        self.taken.setdefault(role["id"], role["permissions"])
        role["permissions"] = str(int(role["permissions"]) & ~P[name])
        self.note(f"Moddy loses {name}")
        self.d.emit("GUILD_ROLE_UPDATE", {"guild_id": GUILD, "role": role})

    async def _give_back(self) -> None:
        for ident, permissions in self.taken.items():
            role = self.d.role(GUILD, ident)
            role["permissions"] = permissions
            self.note("Moddy has its permissions again")
            self.d.emit("GUILD_ROLE_UPDATE", {"guild_id": GUILD, "role": role})
        self.taken.clear()

    async def _delete_role(self) -> None:
        roles = [r for r in self.d.guilds[GUILD]["roles"] if r["id"] not in (
            GUILD, world.ROLE_BOT, world.ROLE_ADMIN)]
        if not roles:
            raise LookupError("no role left")
        role = self.pick(roles)
        self.note(f"the role {role['name']} is deleted")
        forget_role(self.d, GUILD, role)

    async def _delete_channel(self) -> None:
        rooms = [c for c in self.d.channels.values() if c["guild_id"] == GUILD
                 and c["id"] not in (world.GENERAL, world.STAFF)]
        if not rooms:
            raise LookupError("no channel left")
        room = self.pick(rooms)
        self.note(f"#{room['name']} is deleted")
        self.d.remove_channel(room["id"])

    async def _delete_message(self) -> None:
        rooms = [c for c in self.here() if self.d.messages[c["id"]]]
        found = [m for c in rooms for m in self.d.messages[c["id"]].values()
                 if not m.get("ephemeral_for")]
        if not found:
            raise LookupError("no message")
        message = self.pick(found)
        self.note(f"a message is deleted in #{self.d.channels[message['channel_id']]['name']}")
        self.d.drop(message["channel_id"], message["id"])

    async def _leave(self) -> None:
        who = self.pick([u for u in self.present() if u not in (world.OWNER, world.ADMIN)]
                        or [None])
        if who is None:
            raise LookupError("nobody left")
        self.note(f"{PEOPLE[who]} leaves the server")
        self.d.remove_member(GUILD, who)

    async def _join(self) -> None:
        gone = [u for u in PEOPLE if u not in self.d.members[GUILD]]
        if not gone:
            raise LookupError("everybody is here")
        who = self.pick(gone)
        self.d.bans[GUILD].pop(who, None)
        self.note(f"{PEOPLE[who]} joins the server")
        self.d.emit("GUILD_MEMBER_ADD", {**self.d.add_member(GUILD, who), "guild_id": GUILD})

    async def _close_dms(self) -> None:
        who = self.pick(PEOPLE)
        self.d.closed_dms ^= {who}
        self.note(f"{PEOPLE[who]} opens or closes their private messages")

    async def _wait(self) -> None:
        seconds = self.pick((30, 90, 600, 1800))
        self.note(f"{seconds} seconds go by")
        await asyncio.sleep(seconds)

    # -- outages ------------------------------------------------------------- #

    async def _restart(self) -> None:
        self.note("the bot restarts")
        await asyncio.sleep(1)
        for exchange in self.pending:
            exchange.excused = True
        self.stopping = True
        await run.stop(self.d, self.bot)
        self.stopping = False
        await asyncio.sleep(2)
        self.trouble_until, network.delay = -100, 0.08
        self.bot = await run.start(self.d, self.url)

    def _trouble(self, call) -> Optional[Refused]:
        if self.now() < self.trouble_until and network.delay < 0.5 and not self.cut \
                and self.rng.random() < 0.35:
            return Refused(503, 0, "the machine broke Discord on purpose", planned=True)
        return None

    cut = stopping = False

    async def _discord_down(self) -> None:
        self.cut, self.trouble_until = False, self.now() + 12
        self.note("Discord answers with errors for 12 seconds")

    async def _slow(self) -> None:
        network.delay = 0.6
        self.trouble_until = self.now() + 15
        self.note("Discord is slow for 15 seconds")
        asyncio.get_running_loop().call_later(15, setattr, network, "delay", 0.08)

    async def _database_down(self) -> None:
        self.cut, self.trouble_until = True, self.now() + 3
        self.note("the database drops every connection")
        await self.postgres.cut(self.base)


GUILD_INT = int(GUILD)


def _paths(node: Dict, path: str, root: Dict) -> List[tuple]:
    groups = [o for o in node.get("options") or [] if o["type"] in (1, 2)]
    if not groups:
        return [(path, node, root)]
    return [found for o in groups for found in _paths(o, f"{path} {o['name']}", root)]


def _without(value: Any, keys: tuple) -> Any:
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [_without(v, keys) for v in value]
    return value
