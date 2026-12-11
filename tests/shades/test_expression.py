"""P2-14: server emojis, GIF banks, jokes (PLAN §10.1, §10.2, §11)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import config
from actions import runner
from shades import expression, gifs, native_actions, perception, server_emojis
from shades.eval.memredis import FakeRedis
from shades.personality import lint as lint_mod
from tests.actions.fakes import ALICE, BOT, Channel, Guild, Member, context, drain, make_bot
from tests.shades.shade_fakes import CHANNEL, GUILD, perceived

E1, E2, E3 = 111111111111111111, 222222222222222222, 333333333333333333


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)


def emoji(emoji_id, name, *, usable=True, available=True, animated=False):
    return SimpleNamespace(id=emoji_id, name=name, available=available, animated=animated,
                           is_usable=lambda: usable,
                           __str__=lambda self: f"<:{name}:{emoji_id}>")


def use_settings(monkeypatch, cfg: dict):
    import modules.shades as module

    async def get_settings(bot, guild_id):
        return cfg
    monkeypatch.setattr(module, "get_settings", get_settings)


def setup(*, perms=("add_reactions", "read_message_history", "send_messages", "embed_links"),
          initiative=False, **turn):
    bot = make_bot(modules={"shades": "active"})
    bot.redis = FakeRedis()
    guild = Guild(Member(ALICE), me=Member(BOT, position=50, perms=perms))
    channel = Channel(CHANNEL)
    turn.setdefault("request_message_id", 111)
    state = native_actions.TurnState(**turn)
    ctx = context(bot, guild, None if initiative else guild.get_member(ALICE), channel=channel,
                  via_shade="moddy", extras={native_actions.TURN_STATE: state})
    return bot, guild, channel, ctx, state


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

def test_settings_defaults_are_the_restrictive_reading():
    s = expression.settings_of({})
    assert s.gifs.frequency == "rare" and s.gifs.banks == ("moddy", "guild")
    assert not s.jokes.allow_dark and not s.jokes.allow_adult
    s = expression.settings_of({"gifs": {"frequency": "always"}, "jokes": {"allow_dark": "yes"}})
    assert s.gifs.frequency == "rare" and not s.jokes.allow_dark


def test_validate_refuses_bad_shapes():
    expression.validate({"gifs": {"frequency": "never", "banks": ["moddy"]},
                         "jokes": {"allow_dark": True},
                         "server_emojis": {"favorites": [str(E1)], "excluded": []}})
    for bad in ({"gifs": {"frequency": "often"}}, {"jokes": {"allow_adult": 1}},
                {"server_emojis": {"favorites": ["abc"]}}, {"gifs": {"extra": 1}}):
        with pytest.raises(expression.ExpressionError):
            expression.validate(bad)


# --------------------------------------------------------------------------- #
# Server emojis
# --------------------------------------------------------------------------- #

def test_counting_is_capped_per_message():
    text = f"<:pog:{E1}> " * 10 + f"<a:dance:{E2}>"
    assert server_emojis.counts_in(text) == {E1: server_emojis.PER_MESSAGE_CAP, E2: 1}


async def test_counter_is_bounded_and_fed_by_perception():
    redis = FakeRedis()
    for i in range(server_emojis.MAX_TRACKED + 20):
        assert await perception.push(redis, perceived(
            message_id=1000 + i, content=f"hey <:e{i}:{100000000000000000 + i}>"))
    for _ in range(5):
        await perception.push(redis, perceived(message_id=5000, content=f"<:pog:{E1}>"))
    key = server_emojis.count_key(GUILD)
    assert len(redis.zsets[key]) == server_emojis.MAX_TRACKED
    assert (await server_emojis.top_ids(redis, GUILD))[0] == E1
    assert redis.ttls.get(key) == server_emojis.COUNT_TTL_S


async def test_shortlist_keeps_only_usable_emojis_favourites_first():
    redis = FakeRedis()
    guild = SimpleNamespace(id=GUILD, emojis=[
        emoji(E1, "pog"), emoji(E2, "locked", usable=False), emoji(E3, "gone", available=False),
        emoji(444444444444444444, "kek"), emoji(555555555555555555, "nope")])
    for emoji_id, n in ((E1, 3), (E2, 9), (E3, 9), (444444444444444444, 5),
                        (555555555555555555, 8)):
        await redis.zincrby(server_emojis.count_key(GUILD), n, str(emoji_id))
    settings = expression.settings_of({"server_emojis": {
        "favorites": [str(E1)], "excluded": ["555555555555555555"]}}).emojis
    picked = await server_emojis.shortlist(redis, guild, settings)
    assert [e.name for e in picked] == ["pog", "kek"]
    line = server_emojis.note_line(picked)
    assert f"<:pog:{E1}>" in line and "locked" not in line and "nope" not in line
    assert server_emojis.note_line([]) is None


def test_output_fix_tags_names_and_drops_unusable():
    guild = SimpleNamespace(id=GUILD, emojis=[emoji(E1, "pog"), emoji(E2, "locked", usable=False)])
    text = f"nice :pog: but <:locked:{E2}> and <:nitro:999999999999999999> at 12:30"
    assert server_emojis.fix_output(text, guild) == f"nice <:pog:{E1}> but and at 12:30"
    assert server_emojis.fix_output(text, guild, excluded=[E1]).startswith("nice :pog:")


def test_linter_counts_server_emojis_in_the_budget():
    text = f"ok <:aa:{E1}> <:bb:{E2}> <:cc:{E3}> 😂"
    result = lint_mod.lint(text, "en", emojis="rarely")
    assert "emojis" in result.issues
    assert result.text.count("<:") + result.text.count("😂") == 1


async def test_react_accepts_a_name_and_refuses_excluded_or_locked(monkeypatch):
    use_settings(monkeypatch, {"server_emojis": {"excluded": [str(E3)]}})
    bot, guild, channel, ctx, _ = setup()
    guild.emojis = [emoji(E1, "pog"), emoji(E2, "locked", usable=False), emoji(E3, "meh")]
    assert (await runner.run("shades.react", ctx, {"emoji": ":pog:"})).ok
    for value in (f"<:locked:{E2}>", ":locked:", f"<:meh:{E3}>", "meh"):
        assert (await runner.run("shades.react", ctx, {"emoji": value})).reason_code \
            == "emoji_invalid", value
    assert len(channel.reactions) == 1
    await drain(bot)


# --------------------------------------------------------------------------- #
# GIFs
# --------------------------------------------------------------------------- #

def test_urls_must_be_stable_https_hosts():
    assert gifs.check_url("https://media.tenor.com/abc.gif")
    for url, code in (("http://media.tenor.com/a.gif", "gif_url"),
                      ("https://cdn.discordapp.com/attachments/1/2/a.gif", "gif_host"),
                      ("https://media.discordapp.net/a.gif", "gif_host"),
                      ("https://evil.example/a.gif", "gif_host"),
                      ("https://user:pw@media.tenor.com/a.gif", "gif_url")):
        with pytest.raises(gifs.GifError) as exc:
            gifs.check_url(url)
        assert exc.value.code == code, url


def test_tags_vocabulary_and_safesearch_verdict():
    assert gifs.parse_tags("Applause, thumbs up, banana, applause") == ["applause", "thumbs_up"]
    assert gifs.verdict_of(None) == "pending"
    assert gifs.verdict_of({"adult": "VERY_UNLIKELY", "racy": "POSSIBLE"}) == "approved"
    assert gifs.verdict_of({"adult": "UNLIKELY", "violence": "LIKELY"}) == "rejected"


ROWS = [
    {"id": 1, "bank": "moddy", "guild_id": None, "url": "u1", "tags": ["applause"], "state": "approved"},
    {"id": 2, "bank": "guild", "guild_id": GUILD, "url": "u2", "tags": ["applause"], "state": "approved"},
    {"id": 3, "bank": "guild", "guild_id": GUILD, "url": "u3", "tags": ["applause"], "state": "pending"},
    {"id": 4, "bank": "guild", "guild_id": 99, "url": "u4", "tags": ["applause"], "state": "approved"},
    {"id": 5, "bank": "moddy", "guild_id": None, "url": "u5", "tags": ["facepalm"], "state": "approved"},
]


def test_server_bank_only_after_moderation_and_only_here():
    rows = gifs.usable_rows(ROWS, guild_id=GUILD, tag="applause", banks=("moddy", "guild"))
    assert [r["id"] for r in rows] == [1, 2]
    rows = gifs.usable_rows(ROWS, guild_id=GUILD, tag="applause", banks=("guild",))
    assert [r["id"] for r in rows] == [2]


def test_pick_never_repeats_while_another_exists():
    rows = [r for r in ROWS if r["id"] in (1, 2)]
    for _ in range(20):
        assert gifs.pick(rows, [1])["id"] == 2
    assert gifs.pick(rows, [2, 1])["id"] == 1   # all recent: the oldest one
    assert gifs.pick([], []) is None


async def test_frequency_and_serious_conversations():
    redis = FakeRedis()
    kw = dict(guild_id=GUILD, channel_id=CHANNEL, now=1000.0)
    assert await gifs.blocked(redis, frequency="never", **kw) == "gif_off"
    assert await gifs.blocked(None, frequency="rare", **kw) == "gif_redis"
    assert await gifs.blocked(redis, frequency="rare", **kw) is None
    from shades.triggers import mark_serious
    await mark_serious(redis, CHANNEL)
    assert await gifs.blocked(redis, frequency="rare", **kw) == "gif_serious"
    redis = FakeRedis()
    await gifs.record_sent(redis, frequency="rare", gif_id=1, **kw)
    assert await gifs.blocked(redis, frequency="rare", **kw) == "gif_too_soon"
    assert redis.ttls[gifs.cooldown_key(CHANNEL)] == gifs.FREQUENCY_LIMITS["rare"][0]
    redis.values.pop(gifs.cooldown_key(CHANNEL), None)
    for i in range(2):
        await gifs.record_sent(redis, frequency="rare", gif_id=i, **kw)
        redis.values.pop(gifs.cooldown_key(CHANNEL), None)
    assert await gifs.blocked(redis, frequency="rare", **kw) == "gif_too_soon"   # daily cap


class FakeGifRepo:
    def __init__(self, rows=()):
        self.rows = [dict(r) for r in rows]
        self.states = {}

    async def candidates(self, guild_id, tag, banks):
        return list(self.rows)

    async def count_guild(self, guild_id):
        return len(self.rows)

    async def add_guild(self, **kw):
        row = {"id": len(self.rows) + 10, **kw, "state": "pending", "bank": "guild"}
        self.rows.append(row)
        return row

    async def set_state(self, gif_id, state, moderation):
        self.states[gif_id] = (state, moderation)


async def test_gif_send_posts_a_link_and_respects_the_turn(monkeypatch):
    use_settings(monkeypatch, {})
    bot, guild, channel, ctx, state = setup()
    bot.db.gifs = FakeGifRepo(ROWS)
    result = await runner.run("gif.send", ctx, {"tag": "applause"})
    assert result.ok and channel.sent[-1]["content"] in ("u1", "u2")
    assert (await runner.run("gif.send", ctx, {"tag": "applause"})).reason_code == "gif_too_soon"
    bot2, _, channel2, ctx2, state2 = setup()
    bot2.db.gifs = FakeGifRepo(ROWS)
    state2.done["moderation.timeout"] = True
    assert (await runner.run("gif.send", ctx2, {"tag": "applause"})).reason_code == "gif_serious"
    assert (await runner.run("gif.send", ctx2, {"tag": "banana"})).status != "ok"
    assert channel2.sent == []
    await drain(bot)
    await drain(bot2)


async def test_adding_a_server_gif_goes_through_safesearch(monkeypatch):
    from services import shades_gifs

    async def download(url):
        return b"GIF89a", "image/gif"
    monkeypatch.setattr(shades_gifs, "_download", download)
    verdicts = iter([{"adult": "VERY_UNLIKELY"}, {"adult": "VERY_LIKELY"}])

    async def safe_search(data, **kw):
        return SimpleNamespace(as_dict=lambda: next(verdicts))
    repo = FakeGifRepo()
    bot = SimpleNamespace(db=SimpleNamespace(gifs=repo), gateway=SimpleNamespace(
        vision=SimpleNamespace(safe_search=safe_search), google_vision_available=lambda: True))
    add = dict(tags="applause", description="", added_by=ALICE)
    ok = await shades_gifs.add_guild_gif(bot, GUILD, url="https://media.tenor.com/a.gif", **add)
    bad = await shades_gifs.add_guild_gif(bot, GUILD, url="https://media.tenor.com/b.gif", **add)
    assert (ok.status, bad.status) == ("approved", "rejected")
    assert (await shades_gifs.add_guild_gif(
        bot, GUILD, url="https://cdn.discordapp.com/x.gif", **add)).status == "gif_host"
    assert (await shades_gifs.add_guild_gif(
        bot, GUILD, url="https://media.tenor.com/c.gif", tags="banana", description="",
        added_by=ALICE)).status == "gif_tags"
    bot.gateway = SimpleNamespace(vision=None)   # SafeSearch unavailable: never usable
    pending = await shades_gifs.add_guild_gif(bot, GUILD, url="https://media.tenor.com/d.gif",
                                              **add)
    assert pending.status == "pending" and repo.states[pending.gif_id][0] == "pending"


# --------------------------------------------------------------------------- #
# Joke adapters: contract tests on recorded responses
# --------------------------------------------------------------------------- #

BLAGUES_RECORDED = {"id": 108, "type": "dev",
                    "joke": "Pourquoi les développeurs confondent Halloween et Noël ?",
                    "answer": "Parce que Oct 31 = Dec 25."}
JOKEAPI_SINGLE = {"error": False, "category": "Programming", "type": "single",
                  "joke": "I've got a really good UDP joke, but you might not get it.",
                  "flags": {"nsfw": False, "religious": False, "political": False,
                            "racist": False, "sexist": False, "explicit": False},
                  "id": 23, "safe": True, "lang": "en"}
JOKEAPI_MANY = {"error": False, "amount": 2, "jokes": [
    {"category": "Pun", "type": "twopart", "setup": "Why did the scarecrow win an award?",
     "delivery": "He was outstanding in his field.", "flags": {"nsfw": False}, "id": 7,
     "safe": True, "lang": "en"},
    {"category": "Misc", "type": "single", "joke": "x", "flags": {"political": True}, "id": 8,
     "safe": False, "lang": "en"}]}
JOKEAPI_NONE = {"error": True, "internalError": False, "code": 106,
                "message": "No matching joke found", "causedBy": ["No jokes were found"]}


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status, self._body, self.headers = status, body, headers or {}

    async def json(self, content_type=None):
        return self._body

    async def text(self):
        return json.dumps(self._body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, response):
        self.response, self.calls = response, []

    def get(self, url, params=None):
        self.calls.append((url, params))
        return self.response


def spec_of(provider, payload):
    from gateway.spec import CallSpec
    return CallSpec(provider=provider, operation="random", model="random", payload=payload,
                    quota=[], call_type="t", correlation_id="c")


async def test_blagues_adapter_contract():
    from gateway.adapters.blagues import BlaguesAdapter
    from gateway.errors import RateLimitError

    adapter = BlaguesAdapter("token")
    adapter._session = FakeSession(FakeResponse(200, BLAGUES_RECORDED))
    out = await adapter.execute(spec_of("blagues", {"disallow": ["dark", "limit", "blondes"]}))
    assert out.data["jokes"][0]["answer"].startswith("Parce que")
    url, params = adapter._session.calls[0]
    assert url.endswith("/api/random") and ("disallow", "blondes") in params
    adapter._session = FakeSession(FakeResponse(200, BLAGUES_RECORDED))
    await adapter.execute(spec_of("blagues", {"type": "dev"}))
    assert adapter._session.calls[0][0].endswith("/api/type/dev/random")
    adapter._session = FakeSession(FakeResponse(404, {}))
    assert (await adapter.execute(spec_of("blagues", {}))).data == {"jokes": []}
    adapter._session = FakeSession(FakeResponse(429, {}, {"Retry-After": "3"}))
    with pytest.raises(RateLimitError):
        await adapter.execute(spec_of("blagues", {}))


async def test_jokeapi_adapter_contract():
    from gateway.adapters.jokeapi import JokeAPIAdapter, request_of

    url, params = request_of({"lang": "de", "categories": ["Pun", "Nope"],
                              "blacklist": ["nsfw", "racist"], "safe": True, "amount": 50})
    assert url.endswith("/joke/Pun") and params["lang"] == "de" and params["amount"] == "10"
    assert params["blacklistFlags"] == "nsfw,racist" and "safe-mode" in params
    adapter = JokeAPIAdapter()
    for body, n in ((JOKEAPI_SINGLE, 1), (JOKEAPI_MANY, 2)):
        adapter._session = FakeSession(FakeResponse(200, body))
        assert len((await adapter.execute(spec_of("jokeapi", {"lang": "en"}))).data["jokes"]) == n
    adapter._session = FakeSession(FakeResponse(400, JOKEAPI_NONE))
    assert (await adapter.execute(spec_of("jokeapi", {"lang": "en"}))).data == {"jokes": []}


# --------------------------------------------------------------------------- #
# Jokes service
# --------------------------------------------------------------------------- #

class FakeJokes:
    """``gw.jokes`` replaying recorded responses."""

    def __init__(self, responses, providers=("blagues", "jokeapi")):
        self.responses, self.providers, self.calls = responses, providers, []

    def available(self, provider):
        return provider in self.providers

    async def random(self, provider, payload, **kw):
        self.calls.append((provider, payload))
        return self.responses.get((provider, payload.get("lang", "fr")), {"jokes": []})


class FakeLLM:
    def __init__(self, adaptation=None, flagged=()):
        self.adaptation = adaptation or {"works": True, "joke": "Adaptée"}
        self.flagged, self.completions, self.moderations = flagged, 0, 0

    async def complete(self, req):
        self.completions += 1
        assert req.role == "joke_adapt"
        return SimpleNamespace(text=json.dumps(self.adaptation))

    async def moderate(self, text, **kw):
        self.moderations += 1
        from gateway.llm.types import ModerationVerdict
        return ModerationVerdict(flagged=any(f in text for f in self.flagged), model="m")


def joke_bot(responses, llm=None, providers=("blagues", "jokeapi")):
    return SimpleNamespace(redis=FakeRedis(), gateway=SimpleNamespace(
        jokes=FakeJokes(responses, providers), llm=llm or FakeLLM()))


def blagues(*ids, type_="global"):
    return {"jokes": [{"id": i, "type": type_, "joke": f"Blague {i}", "answer": "Réponse"}
                      for i in ids]}


def jokeapi(*ids, lang="en", category="Misc"):
    return {"jokes": [{"id": i, "category": category, "lang": lang, "joke": f"Joke {i}",
                       "setup": "", "delivery": "", "flags": {}, "safe": True} for i in ids]}


SAFE = expression.JokeSettings()


def test_order_by_language():
    from services import jokes_service as js
    assert js.native_order("fr") == ["blagues", "jokeapi"]
    assert js.native_order("es") == ["jokeapi"]
    assert ("jokeapi", "en") not in js.adaptation_order("en")
    assert js.adaptation_order("es")[0] == ("jokeapi", "en")


async def test_native_joke_first_and_never_twice_on_the_server():
    from services import jokes_service as js

    bot = joke_bot({("blagues", "fr"): blagues(1, 2)})
    told = set()
    for _ in range(2):
        joke = await js.random_joke(bot, guild_id=GUILD, language="fr", nsfw=False, settings=SAFE)
        assert joke.source == "blagues" and joke.key not in told
        told.add(joke.key)
    assert len(bot.gateway.jokes.calls) == 1   # the pool served the second one
    # Both told: no repetition, Blagues API asked again, then the adaptation path.
    third = await js.random_joke(bot, guild_id=GUILD, language="fr", nsfw=False, settings=SAFE)
    assert third is None or third.key not in told


async def test_adaptation_is_cached_and_dropped_when_it_does_not_work():
    from services import jokes_service as js

    llm = FakeLLM()
    bot = joke_bot({("jokeapi", "en"): jokeapi(5)}, llm=llm)
    joke = await js.random_joke(bot, guild_id=GUILD, language="es", nsfw=False, settings=SAFE)
    assert joke.text == "Adaptée" and joke.lang == "es" and joke.adapted_from == "jokeapi:5"
    other_guild = GUILD + 1
    again = await js.random_joke(bot, guild_id=other_guild, language="es", nsfw=False,
                                 settings=SAFE)
    assert again.text == "Adaptée" and llm.completions == 1   # once for all of Moddy
    llm2 = FakeLLM({"works": False, "joke": ""})
    bot2 = joke_bot({("jokeapi", "en"): jokeapi(6)}, llm=llm2)
    assert await js.random_joke(bot2, guild_id=GUILD, language="es", nsfw=False,
                                settings=SAFE) is None
    assert json.loads(bot2.redis.values[js.adapt_key("es", "jokeapi:6")])["works"] is False


async def test_moderation_before_first_use():
    from services import jokes_service as js

    bot = joke_bot({("blagues", "fr"): blagues(1)}, llm=FakeLLM(flagged=("Blague 1",)),
                   providers=("blagues",))
    assert await js.random_joke(bot, guild_id=GUILD, language="fr", nsfw=False,
                                settings=SAFE) is None
    assert bot.redis.values[js.ok_key("fr", "blagues:1")] == "0"


async def test_sensitive_categories():
    from services import jokes_service as js

    with pytest.raises(js.JokeError):
        await js.random_joke(joke_bot({}), guild_id=GUILD, language="en", nsfw=False,
                             settings=SAFE, category="dark")
    adult_ok = expression.JokeSettings(allow_adult=True)
    assert "adult" not in js.allowed_categories(adult_ok, nsfw=False)
    assert "adult" in js.allowed_categories(adult_ok, nsfw=True)
    src = js.JokeAPISource()
    payload = src.payload("en", set(js.SAFE_CATEGORIES), set(js.SAFE_CATEGORIES))
    assert {"nsfw", "explicit", "racist", "sexist", "religious", "political"} <= set(
        payload["blacklist"]) and payload["safe"] and "Dark" not in payload["categories"]
    assert set(js.BlaguesSource().payload("fr", {"general", "dev"}, {"general", "dev"})["disallow"]) == {
        "blondes", "dark", "limit"}
    # A dark joke slipping through a source is still dropped.
    assert src.parse({"id": 1, "category": "Dark", "joke": "x", "flags": {}, "lang": "en"},
                     "en").category == "dark"
    bot = joke_bot({("jokeapi", "en"): jokeapi(9, category="Dark")}, providers=("jokeapi",))
    assert await js.random_joke(bot, guild_id=GUILD, language="en", nsfw=False,
                                settings=SAFE) is None


async def test_jokes_random_action_and_never_as_initiative(monkeypatch):
    use_settings(monkeypatch, {})
    bot, guild, channel, ctx, _ = setup(locale="fr")
    bot.gateway = SimpleNamespace(jokes=FakeJokes({("blagues", "fr"): blagues(3)}),
                                  llm=FakeLLM())
    result = await runner.run("jokes.random", ctx, {})
    assert result.ok and result.data["joke"].startswith("Blague 3")
    bot2, _, _, ctx2, _ = setup(initiative=True)
    bot2.gateway = bot.gateway
    assert (await runner.run("jokes.random", ctx2, {})).status != "ok"
    await drain(bot)
    await drain(bot2)


# --------------------------------------------------------------------------- #
# /config panel
# --------------------------------------------------------------------------- #

def test_panel_builds_and_edits():
    from modules.configs import shades_expression_config as panel

    guild = SimpleNamespace(id=GUILD, emojis=[emoji(E1, "pog"), emoji(E2, "kek")])
    view = panel.ShadesExpressionView(None, "fr", guild=guild, config={
        "server_emojis": {"favorites": [str(E1)]}, "jokes": {"allow_dark": True}},
        gifs=[{"id": 2, "state": "approved", "tags": ["applause"], "url": "https://x"}])
    ids = {getattr(c, "custom_id", None) for c in view.walk_children()}
    assert set(panel.CID.values()) <= ids
    assert panel.ShadesExpressionView().__persistent__
    cfg = panel.apply_ids({"server_emojis": {"excluded": [str(E1)]}}, "favorites", [str(E1)])
    assert cfg["server_emojis"] == {"favorites": [str(E1)], "excluded": []}
    assert panel.apply_joke_switch({}, "allow_adult")["jokes"]["allow_adult"] is True
    assert panel.apply_frequency({}, "often") == {}
