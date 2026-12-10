"""Fakes for the custom shades tests (P2-09): an in-memory ``bot.db.custom_shades``,
a module manager holding configs, a guild with permissions, Discord's member PATCH."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from shades.eval.memredis import FakeRedis
from shades.personality import presets


class FakeCustomShadesRepo:
    """Same methods and semantics as ``db/repositories/custom_shades.py``."""

    def __init__(self):
        self.shades: Dict[int, Dict[str, Any]] = {}
        self.deployments: Dict[int, Dict[str, Any]] = {}
        self.rules: Dict[int, List[tuple]] = {}
        self._next = 1

    async def create_shade(self, *, owner_user_id, name, aliases, personality, sheet_digest,
                           avatar=None, avatar_type=None):
        sid = self._next
        self._next += 1
        self.shades[sid] = dict(id=sid, owner_user_id=owner_user_id, name=name,
                                aliases=list(aliases), personality=copy.deepcopy(personality),
                                sheet_digest=sheet_digest, avatar=avatar, avatar_type=avatar_type,
                                version=1)
        return self._public(self.shades[sid])

    @staticmethod
    def _public(row, with_avatar=False):
        out = {k: copy.deepcopy(v) for k, v in row.items() if k != "avatar"}
        out["has_avatar"] = row.get("avatar") is not None
        if with_avatar:
            out["avatar"] = row.get("avatar")
        return out

    async def get_shade(self, shade_id, *, with_avatar=False):
        row = self.shades.get(int(shade_id))
        return self._public(row, with_avatar) if row else None

    async def shades_of(self, owner_user_id, *, limit=25):
        return [self._public(r) for r in self.shades.values()
                if r["owner_user_id"] == owner_user_id][:limit]

    async def count_owned(self, owner_user_id):
        return len([r for r in self.shades.values() if r["owner_user_id"] == owner_user_id])

    async def update_sheet(self, shade_id, owner_user_id, *, name, aliases, personality,
                           sheet_digest):
        row = self.shades.get(shade_id)
        if not row or row["owner_user_id"] != owner_user_id:
            return None
        row.update(name=name, aliases=list(aliases), personality=copy.deepcopy(personality),
                   sheet_digest=sheet_digest, version=row["version"] + 1)
        return self._public(row)

    async def set_avatar(self, shade_id, owner_user_id, *, avatar, avatar_type):
        row = self.shades.get(shade_id)
        if not row or row["owner_user_id"] != owner_user_id:
            return None
        row.update(avatar=avatar, avatar_type=avatar_type, version=row["version"] + 1)
        return self._public(row)

    async def delete_shade(self, shade_id, owner_user_id):
        row = self.shades.get(shade_id)
        if not row or row["owner_user_id"] != owner_user_id:
            return False
        del self.shades[shade_id]
        for gid in [g for g, d in self.deployments.items() if d["shade_id"] == shade_id]:
            del self.deployments[gid]  # ON DELETE CASCADE
        return True

    async def deployment(self, guild_id):
        dep = self.deployments.get(guild_id)
        if dep is None:
            return None
        out = {k: copy.deepcopy(v) for k, v in dep.items() if k != "previous_avatar"}
        out["has_previous_avatar"] = dep.get("previous_avatar") is not None
        return out

    async def previous_avatar(self, guild_id):
        dep = self.deployments.get(guild_id) or {}
        return dep.get("previous_avatar"), dep.get("previous_avatar_type")

    async def deployments_of(self, shade_id, *, limit=1000):
        return [await self.deployment(g) for g, d in sorted(self.deployments.items())
                if d["shade_id"] == shade_id][:limit]

    async def upsert_deployment(self, *, guild_id, shade_id, deployed_by):
        dep = self.deployments.get(guild_id)
        if dep is None:  # guild_id is the key: one deployment per server
            dep = dict(guild_id=guild_id, previous_identity=None, previous_avatar=None,
                       previous_avatar_type=None, identity_applied=False, applied_version=None,
                       settings={})
            self.deployments[guild_id] = dep
        dep.update(shade_id=shade_id, deployed_by=deployed_by, active=True,
                   identity_status="pending", identity_error=None)
        return await self.deployment(guild_id)

    async def save_previous_identity(self, guild_id, identity, avatar, avatar_type):
        self.deployments[guild_id].update(previous_identity=copy.deepcopy(identity),
                                          previous_avatar=avatar,
                                          previous_avatar_type=avatar_type)

    async def set_identity_state(self, guild_id, *, status, applied=None, error=None,
                                 version=None):
        dep = self.deployments.get(guild_id)
        if dep is None:
            return
        dep["identity_status"] = status
        dep["identity_error"] = error
        if applied is not None:
            dep["identity_applied"] = applied
        if version is not None:
            dep["applied_version"] = version

    async def deactivate(self, guild_id):
        if guild_id in self.deployments:
            self.deployments[guild_id]["active"] = False
            return True
        return False

    async def delete_deployment(self, guild_id):
        return self.deployments.pop(guild_id, None) is not None

    async def current_rules(self, guild_id):
        versions = self.rules.get(guild_id) or []
        return versions[-1] if versions else (0, [])

    async def save_rules(self, guild_id, rules, created_by):
        versions = self.rules.setdefault(guild_id, [])
        version = (versions[-1][0] if versions else 0) + 1
        versions.append((version, list(rules)))
        return version


class FakeMemories:
    def __init__(self):
        self.notes = []

    async def delete_shade_notes(self, shade_id, *, limit=5000):
        before = len(self.notes)
        self.notes = [n for n in self.notes if n["shade_id"] != shade_id]
        return before - len(self.notes)


class FakeModuleManager:
    def __init__(self):
        self.configs: Dict[tuple, Dict[str, Any]] = {}

    async def get_module_instance(self, guild_id, module_id):
        return None

    async def get_module_config(self, guild_id, module_id):
        config = self.configs.get((guild_id, module_id))
        return copy.deepcopy(config) if config is not None else None

    async def save_module_config(self, guild_id, module_id, config, actor_id=None, locale=None):
        previous = self.configs.get((guild_id, module_id)) or {}
        stored = copy.deepcopy(config)
        if "state" not in stored and "state" in previous:
            stored["state"] = previous["state"]
        self.configs[(guild_id, module_id)] = stored
        return True, None


class FakeHTTP:
    """``PATCH /guilds/{id}/members/@me``: records the payloads, may fail."""

    def __init__(self):
        self.calls: List[tuple] = []
        self.fail: Dict[int, List[Any]] = {}   # guild -> queue of exceptions

    async def patch(self, bot, guild_id, payload, *, reason=None):
        queue = self.fail.get(guild_id)
        if queue:
            raise queue.pop(0)
        self.calls.append((guild_id, dict(payload)))
        out = {}
        if payload.get("avatar"):
            out["avatar"] = f"hash{len(self.calls)}"
        return out


def guild(guild_id: int, *, manage: tuple = (1,), change_nickname: bool = True):
    def member(uid):
        return SimpleNamespace(id=uid, guild_permissions=SimpleNamespace(
            manage_guild=uid in manage))
    return SimpleNamespace(id=guild_id, name=f"g{guild_id}", get_member=member,
                           me=SimpleNamespace(guild_permissions=SimpleNamespace(
                               change_nickname=change_nickname)))


def make_bot(*, guilds=(), premium=(), monkeypatch=None):
    repo = FakeCustomShadesRepo()
    bot = SimpleNamespace(
        db=SimpleNamespace(custom_shades=repo, memories=FakeMemories()),
        redis=FakeRedis(), module_manager=FakeModuleManager(),
        user=SimpleNamespace(id=999), tech_logger=None, spawned=[],
        guilds={g.id: g for g in guilds}, premium=set(premium))
    bot.get_guild = lambda gid: bot.guilds.get(gid)
    bot.spawn = lambda coro, name=None: bot.spawned.append(coro)
    http = FakeHTTP()
    bot.http_fake = http
    if monkeypatch is not None:
        import modules.bot_customization as bc

        async def access(_bot, guild_id):
            return guild_id in _bot.premium

        monkeypatch.setattr(bc, "has_identity_access", access)
        monkeypatch.setattr(bc, "patch_self_member", http.patch)
    return bot


async def drain(bot):
    while bot.spawned:
        await bot.spawned.pop(0)


def preset_data(preset="archivist", **identity) -> Dict[str, Any]:
    data = presets.get(preset).model_dump(mode="json")
    data["identity"].update(identity)
    return data


class CheckLLM:
    """``gateway.llm`` for the checks: moderation + the bypass checker."""

    def __init__(self, *, flagged=False, safe=True, fail=False, text=None):
        self.flagged, self.safe, self.fail, self.text = flagged, safe, fail, text
        self.requests = []
        self.moderated = []

    async def moderate(self, text, **kwargs):
        self.moderated.append(text)
        if self.fail:
            raise RuntimeError("provider down")
        return SimpleNamespace(flagged=self.flagged)

    async def complete(self, req):
        self.requests.append(req)
        if self.fail:
            raise RuntimeError("provider down")
        text = self.text if self.text is not None else (
            '{"safe": %s, "reason": "x"}' % ("true" if self.safe else "false"))
        return SimpleNamespace(text=text, finish_reason="stop")


def with_llm(bot, llm: Optional[CheckLLM] = None):
    bot.gateway = SimpleNamespace(llm=llm or CheckLLM())
    return bot
