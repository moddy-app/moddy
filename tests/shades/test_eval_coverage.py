"""Every charter rule has at least one eval case (P1-09 §5.4, PLAN §7 bis)."""

from shades.eval import run


def test_every_charter_rule_has_a_case():
    covered = run.coverage(run.load_cases())
    missing = sorted(rule for rule, ids in covered.items() if not ids)
    assert not missing, f"charter rules without an eval case: {missing}"


def test_unknown_rule_ids_are_not_counted_as_coverage():
    from shades import charter

    covered = run.coverage([{"id": "x", "rule_ids": ["RL-99"]}])
    assert set(charter.load().rules) <= set(covered)
    assert all(not ids for rule, ids in covered.items() if rule != "RL-99")
