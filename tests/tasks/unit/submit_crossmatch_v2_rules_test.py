from typing import Any

import numpy as np
import pytest

from app.lib.crossmatch import parameters
from app.lib.crossmatch.rules.base import PairBatch
from app.lib.crossmatch.rules.builtins import ClaimedPgc, MatchingName, Nature, Redshift, WithinRadius
from app.lib.crossmatch.rules.engine import accept_outcome, evaluate_rules, parse_rules, surviving_by_record


def _batch(**kwargs: Any) -> PairBatch:
    defaults: dict[str, Any] = {
        "record_ids": np.array(["a", "a", "b"], dtype=np.str_),
        "candidate_pgcs": np.array([1, 2, 3], dtype=np.int64),
        "distance_arcsec": np.array([10.0, 100.0, 5.0], dtype=np.float64),
        "same_name": np.array([True, False, True], dtype=np.bool_),
        "claimed_pgc": np.array([1, 1, 9], dtype=np.int64),
        "claimed_pgc_exists": np.array([True, True, False], dtype=np.bool_),
        "record_redshift": np.array([0.01, 0.01, 0.02], dtype=np.float64),
        "candidate_redshift": np.array([0.011, 0.05, 0.02], dtype=np.float64),
        "record_type": np.array(["G", "G", "ext"], dtype=np.str_),
        "candidate_type": np.array(["ext", "S", "G"], dtype=np.str_),
    }
    defaults.update(kwargs)
    return PairBatch(**defaults)


def test_within_radius() -> None:
    mask = WithinRadius(radius_arcsec=60).evaluate(_batch())
    assert mask.tolist() == [True, False, True]


def test_matching_name() -> None:
    assert MatchingName().evaluate(_batch()).tolist() == [True, False, True]


def test_claimed_pgc() -> None:
    assert ClaimedPgc(column="pgc").evaluate(_batch()).tolist() == [True, False, False]


def test_redshift() -> None:
    assert Redshift(tolerance=0.005).evaluate(_batch()).tolist() == [True, False, True]


def test_nature() -> None:
    assert Nature().evaluate(_batch()).tolist() == [True, False, True]


def test_similar_types_is_symmetric() -> None:
    for left, rights in parameters.SIMILAR_TYPES.items():
        assert left not in rights
        for right in rights:
            assert left in parameters.SIMILAR_TYPES[right]


@pytest.mark.parametrize(
    ("record_type", "candidate_type", "expected"),
    [
        ("QSO", "G", True),
        ("G", "QSO", True),
        ("QSO", "ext", True),
        ("QSO", "?", True),
        ("?", "QSO", True),
        ("*", "?", True),
        ("?", "*", True),
        ("*", "G", False),
        ("G", "*", False),
        ("*", "QSO", False),
        ("QSO", "*", False),
        ("", "G", False),
    ],
)
def test_nature_symmetric_pairs(record_type: str, candidate_type: str, expected: bool) -> None:
    batch = _batch(
        record_ids=np.array(["a"], dtype=np.str_),
        candidate_pgcs=np.array([1], dtype=np.int64),
        record_type=np.array([record_type], dtype=np.str_),
        candidate_type=np.array([candidate_type], dtype=np.str_),
    )
    assert Nature().evaluate(batch).tolist() == [expected]


def test_rules_mode_and_or() -> None:
    batch = _batch(
        distance_arcsec=np.array([10.0, 100.0, 5.0], dtype=np.float64),
        same_name=np.array([True, True, False], dtype=np.bool_),
    )
    rules = [("within_radius", WithinRadius(radius_arcsec=60)), ("matching_name", MatchingName())]
    and_mask, _ = evaluate_rules(batch, rules, "and")
    or_mask, _ = evaluate_rules(batch, rules, "or")
    assert and_mask.tolist() == [True, False, False]
    assert or_mask.tolist() == [True, True, True]


def test_empty_rules_keep_all() -> None:
    batch = _batch()
    mask, per_rule = evaluate_rules(batch, [], "and")
    assert mask.tolist() == [True, True, True]
    assert per_rule == {}
    assert surviving_by_record(batch, mask) == {"a": [1, 2], "b": [3]}


def test_accept_mode() -> None:
    assert accept_outcome(0, "no_candidates") == "new"
    assert accept_outcome(0, "exactly_one") is None
    assert accept_outcome(1, "exactly_one") == "existing"
    assert accept_outcome(1, "no_candidates") is None
    assert accept_outcome(0, "both") == "new"
    assert accept_outcome(1, "both") == "existing"
    assert accept_outcome(2, "both") is None


def test_parse_rules() -> None:
    parsed = parse_rules({"within_radius": {"radius_arcsec": 30}, "matching_name": {}})
    assert len(parsed) == 2
    with pytest.raises(ValueError, match="unknown"):
        parse_rules({"missing": {}})
