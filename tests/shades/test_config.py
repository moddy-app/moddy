"""shades/config.py: defaults, validation, unknown keys kept, channel helpers."""

from __future__ import annotations

import pytest

from shades.config import (
    MAX_CHANNELS_PER_LIST,
    ShadesConfig,
    ShadesConfigError,
    default_config,
    load_config,
    parse_config,
)


def test_defaults_are_paused_moddy_with_nothing_excluded():
    assert default_config() == {
        "state": "paused",
        "shade_id": "moddy",
        "channels": {"ignored": [], "blind": [], "confidential": []},
        "commanders": {"mode": "perms", "roles": []},
        "block_permission": "moderate_members",
        "voice": "on_demand",
        # P2-01 (PLAN §7.4, §7.7, §12)
        "confirmation": {"mode": "critical", "actions": []},
        "judge_threshold": "HIGH",
        "delegation": {"enabled": True, "actions": "all", "approvers": "perms"},
        # P2-04 (PLAN §6.4 bis)
        "pins": {"on_own": True, "max_per_channel_day": 3},
        # P2-06 (PLAN §9.3, §12)
        "memory": {"guild": True, "channel": True, "export_cap": "same_shade"},
    }
    assert parse_config(None).to_storage() == default_config()
    assert parse_config({}).to_storage() == default_config()


@pytest.mark.parametrize("state", ["paused", "simulation", "active"])
def test_every_state_round_trips(state):
    assert parse_config({"state": state}).state == state


def test_unknown_keys_survive_a_round_trip_at_every_level():
    raw = {
        "state": "active",
        "initiative": {"enabled": True, "intensity": "discrete"},  # part 2 key
        "triggers": [{"word": "quoi", "kind": "reply"}],
        "channels": {"ignored": [1], "dedicated": {"5": "games"}},  # part 2 sub-key
        "commanders": {"mode": "roles", "roles": [9], "future": 1},
    }
    out = parse_config(raw).to_storage()
    assert out["initiative"] == raw["initiative"]
    assert out["triggers"] == raw["triggers"]
    assert out["channels"]["dedicated"] == {"5": "games"}
    assert out["commanders"]["future"] == 1
    # and a second pass changes nothing
    assert parse_config(out).to_storage() == out


def test_snowflakes_given_as_strings_are_stored_as_ints_without_duplicates():
    cfg = parse_config({"channels": {"blind": ["123", 123, 456]}})
    assert cfg.channels.blind == [123, 456]


@pytest.mark.parametrize("raw,code", [
    ({"state": "on"}, "invalid_state"),
    ({"shade_id": "luna"}, "invalid_shade"),
    ({"channels": {"ignored": ["abc"]}}, "invalid_channel_id"),
    ({"channels": {"ignored": [True]}}, "invalid_channel_id"),
    ({"channels": {"ignored": [-4]}}, "invalid_channel_id"),
    ({"channels": {"blind": "123"}}, "invalid_channel_id"),
    ({"channels": "nope"}, "invalid_shape"),
    ({"commanders": {"mode": "everyone"}}, "invalid_commanders_mode"),
    ({"commanders": {"roles": ["x"]}}, "invalid_role_id"),
    ({"block_permission": "be_god"}, "invalid_permission"),
    ({"block_permission": 3}, "invalid_permission"),
    ({"voice": "always"}, "invalid_voice"),
    ([], "invalid_shape"),
])
def test_invalid_values_give_a_stable_code(raw, code):
    with pytest.raises(ShadesConfigError) as info:
        parse_config(raw)
    assert info.value.code == code


def test_list_limits():
    too_many = list(range(1, MAX_CHANNELS_PER_LIST + 2))
    with pytest.raises(ShadesConfigError) as info:
        parse_config({"channels": {"confidential": too_many}})
    assert info.value.code == "too_many_channels" and info.value.params == {"max": 25}
    with pytest.raises(ShadesConfigError) as info:
        parse_config({"commanders": {"roles": list(range(1, 27))}})
    assert info.value.code == "too_many_roles"
    assert parse_config({"channels": {"ignored": too_many[:-1]}})  # exactly the cap


def test_any_discord_permission_flag_is_accepted():
    assert parse_config({"block_permission": "manage_messages"}).block_permission == \
        "manage_messages"


def test_invalid_permission_carries_the_value():
    with pytest.raises(ShadesConfigError) as info:
        parse_config({"block_permission": "nope"})
    assert info.value.params == {"permission": "nope"}


def test_lenient_load_falls_back_to_paused_defaults():
    cfg, error = load_config({"state": "active", "voice": "loud"})
    assert error is not None and error.code == "invalid_voice"
    assert cfg.state == "paused"  # a broken config never switches the shade on
    cfg, error = load_config({"state": "active"})
    assert error is None and cfg.state == "active"


class TestChannelHelpers:
    cfg = ShadesConfig.model_validate({"channels": {
        "ignored": [1], "blind": [2], "confidential": [3]}})

    def test_ignored_and_blind_are_not_perceived(self):
        assert not self.cfg.perceives(1)
        assert not self.cfg.perceives(2)
        assert self.cfg.perceives(3) and self.cfg.perceives(99)

    def test_only_blind_is_blind(self):
        assert self.cfg.is_blind(2) and not self.cfg.is_blind(1)

    def test_confidential(self):
        assert self.cfg.is_confidential(3) and not self.cfg.is_confidential(1)

    def test_a_thread_follows_its_parent(self):
        assert not self.cfg.perceives(500, parent_id=1)
        assert self.cfg.is_blind(500, parent_id=2)
        assert self.cfg.is_confidential(500, parent_id=3)
        assert self.cfg.perceives(500, parent_id=99)

    def test_none_channel_is_perceived_by_default(self):
        assert self.cfg.perceives(None)


def test_importing_the_core_pulls_nothing_heavy():
    """PLAN §14.1: loading Shades' core imports no provider SDK / database."""
    import subprocess
    import sys
    code = (
        "import sys; import shades, shades.config, shades.builtin;"
        "bad=[m for m in ('discord','asyncpg','openai','anthropic','torch','db','modules')"
        " if m in sys.modules]; print(','.join(bad))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == ""


# --------------------------------------------------------------------------- #
# P2-01: confirmation, judge threshold, delegation
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("raw,code", [
    ({"confirmation": {"mode": "sometimes"}}, "invalid_confirmation_mode"),
    ({"confirmation": {"actions": ["no dots"]}}, "invalid_action_id"),
    ({"judge_threshold": "CRITICAL"}, "invalid_judge_threshold"),   # HIGH is always judged
    ({"judge_threshold": "LOW"}, "invalid_judge_threshold"),
    ({"delegation": {"enabled": "yes"}}, "invalid_delegation"),
    ({"delegation": {"approvers": ["abc"]}}, "invalid_role_id"),
    ({"confirmation": {"actions": [f"a.b{i}" for i in range(51)]}}, "too_many_actions"),
])
def test_p2_01_keys_are_validated(raw, code):
    from shades.config import ShadesConfigError

    with pytest.raises(ShadesConfigError) as exc:
        parse_config(raw)
    assert exc.value.code == code


def test_p2_01_keys_reach_the_policy():
    from actions.policy import PolicySettings
    from actions.spec import Risk

    config = parse_config({"confirmation": {"mode": "selected", "actions": ["roles.add"]},
                           "judge_threshold": "MEDIUM",
                           "delegation": {"enabled": False, "approvers": ["123"],
                                          "actions": ["channels.create"], "later": 1}})
    settings = PolicySettings.from_config(config)
    assert settings.confirm_mode == "selected" and settings.confirm_actions == {"roles.add"}
    assert settings.judge_threshold == Risk.MEDIUM
    assert settings.delegation is False and settings.approvers == (123,)
    assert settings.delegation_actions == {"channels.create"}
    assert config.to_storage()["delegation"]["later"] == 1              # unknown key kept
    assert PolicySettings.from_config(None) == PolicySettings()        # broken → defaults
