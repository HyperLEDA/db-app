from typing import Any

import numpy as np
import pytest

from app.lib import formula
from app.lib.crossmatch import parameters
from app.lib.crossmatch.rules.base import PairBatch, RuleDep
from app.lib.crossmatch.rules.builtins import ClaimedPgc, MatchingName, Nature, PValue, Redshift, WithinRadius
from app.lib.crossmatch.rules.engine import accept_outcome, evaluate_rules, parse_rules, surviving_by_record


def _batch(**kwargs: Any) -> PairBatch:
    defaults: dict[str, Any] = {
        "record_ids": np.array([1, 1, 2], dtype=np.int64),
        "candidate_pgcs": np.array([1, 2, 3], dtype=np.int64),
        "record_ra": np.array([10.0, 10.0, 50.0], dtype=np.float64),
        "record_e_ra": np.array([0.001, 0.001, 0.001], dtype=np.float64),
        "record_dec": np.array([20.0, 20.0, 60.0], dtype=np.float64),
        "record_e_dec": np.array([0.001, 0.001, 0.001], dtype=np.float64),
        "candidate_ra": np.array([10.0, 10.1, 50.0], dtype=np.float64),
        "candidate_e_ra": np.array([0.001, 0.001, 0.001], dtype=np.float64),
        "candidate_dec": np.array([20.0, 20.1, 60.0], dtype=np.float64),
        "candidate_e_dec": np.array([0.001, 0.001, 0.001], dtype=np.float64),
        "same_name": np.array([True, False, True], dtype=np.bool_),
        "claimed_pgc": np.array([1, 1, 9], dtype=np.int64),
        "claimed_pgc_exists": np.array([True, True, False], dtype=np.bool_),
        "record_redshift": np.array([0.01, 0.01, 0.02], dtype=np.float64),
        "record_redshift_error": np.array([0.0001, 0.0001, 0.0001], dtype=np.float64),
        "candidate_redshift": np.array([0.011, 0.05, 0.02], dtype=np.float64),
        "candidate_redshift_error": np.array([0.0001, 0.0001, 0.0001], dtype=np.float64),
        "record_type": np.array(["G", "G", "G"], dtype=np.str_),
        "candidate_type": np.array(["G", "G", "*"], dtype=np.str_),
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
    batch = _batch(
        record_type=np.array(["G", "G", "ext"], dtype=np.str_),
        candidate_type=np.array(["ext", "S", "G"], dtype=np.str_),
    )
    assert Nature().evaluate(batch).tolist() == [True, False, True]


def test_pvalue() -> None:
    batch = _batch(candidate_redshift=np.array([0.01, 0.05, 0.02], dtype=np.float64))
    assert PValue(min_p=0.3).evaluate(batch).tolist() == [True, False, False]


def test_pvalue_requires_measurements() -> None:
    batch = _batch(
        record_ra=np.array([np.nan], dtype=np.float64),
        record_e_ra=np.array([0.001], dtype=np.float64),
        record_dec=np.array([20.0], dtype=np.float64),
        record_e_dec=np.array([0.001], dtype=np.float64),
        candidate_ra=np.array([10.0], dtype=np.float64),
        candidate_e_ra=np.array([0.001], dtype=np.float64),
        candidate_dec=np.array([20.0], dtype=np.float64),
        candidate_e_dec=np.array([0.001], dtype=np.float64),
        record_redshift=np.array([np.nan], dtype=np.float64),
        record_redshift_error=np.array([np.nan], dtype=np.float64),
        candidate_redshift=np.array([np.nan], dtype=np.float64),
        candidate_redshift_error=np.array([np.nan], dtype=np.float64),
        record_type=np.array(["G"], dtype=np.str_),
        candidate_type=np.array(["G"], dtype=np.str_),
        record_ids=np.array([1], dtype=np.int64),
        candidate_pgcs=np.array([1], dtype=np.int64),
    )
    assert PValue(min_p=0.0).evaluate(batch).tolist() == [False]


@pytest.mark.parametrize("min_p", [0, 0.001, 0.05, 0.95])
def test_custom_pvalue_formula_matches_builtin(min_p: float) -> None:
    coordinates = """
        coordinates_chi_squared(
            record("ra"), record("dec"), record("e_ra"), record("e_dec"),
            candidate("ra"), candidate("dec"), candidate("e_ra"), candidate("e_dec")
        )
    """
    redshift = """
        chi_squared_term(
            record("redshift") - candidate("redshift"),
            record("redshift_error"), candidate("redshift_error")
        )
    """
    expression = f"""
        chi_squared_sf(
            where(isfinite({coordinates}), {coordinates}, 0)
            + where(isfinite({redshift}), {redshift}, 0)
            + where(
                isin(record("type"), "ClG", "M2", "M3", "M+")
                != isin(candidate("type"), "ClG", "M2", "M3", "M+"),
                25,
                where(
                    or_(
                        and_(record("type") == "*", isin(candidate("type"), "G", "ext")),
                        and_(candidate("type") == "*", isin(record("type"), "G", "ext"))
                    ),
                    4,
                    0
                )
            ),
            2 * isfinite({coordinates}) + isfinite({redshift})
        ) >= {min_p}
    """
    batch = PairBatch(
        np.arange(4, dtype=np.int64),
        np.arange(4, dtype=np.int64),
        record_ra=np.array([359.999, np.nan, 3.0, np.nan]),
        record_dec=np.zeros(4),
        record_e_ra=np.full(4, 0.001),
        record_e_dec=np.full(4, 0.001),
        candidate_ra=np.array([0.0, 2.0, 3.0, 4.0]),
        candidate_dec=np.zeros(4),
        candidate_e_ra=np.full(4, 0.001),
        candidate_e_dec=np.full(4, 0.001),
        record_redshift=np.array([0.02, 0.02, np.nan, np.nan]),
        candidate_redshift=np.full(4, 0.02),
        record_redshift_error=np.full(4, 0.001),
        candidate_redshift_error=np.full(4, 0.001),
        record_type=np.array(["G", "*", "ClG", ""]),
        candidate_type=np.array(["G", "G", "G", "G"]),
    )
    rule = parse_rules({"custom": {"expression": expression}})[0]
    np.testing.assert_array_equal(rule.evaluate(batch), PValue(min_p=min_p).evaluate(batch))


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
        record_ids=np.array([1], dtype=np.int64),
        candidate_pgcs=np.array([1], dtype=np.int64),
        record_type=np.array([record_type], dtype=np.str_),
        candidate_type=np.array([candidate_type], dtype=np.str_),
    )
    assert Nature().evaluate(batch).tolist() == [expected]


def test_rules_mode_and_or() -> None:
    batch = _batch(same_name=np.array([True, True, False], dtype=np.bool_))
    rules = [("within_radius", WithinRadius(radius_arcsec=60)), ("matching_name", MatchingName())]
    and_mask, _ = evaluate_rules(batch, rules, "and")
    or_mask, _ = evaluate_rules(batch, rules, "or")
    assert and_mask.tolist() == [True, False, False]
    assert or_mask.tolist() == [True, True, True]


@pytest.mark.parametrize(
    ("expression", "deps"),
    [
        ("True", set()),
        ('record("id") != candidate("pgc")', set()),
        ('record("e_ra") < candidate("e_dec")', {RuleDep.COORDINATES}),
        ('record("redshift_error") < candidate("redshift_error")', {RuleDep.REDSHIFT}),
        ('candidate("type") == "name"', {RuleDep.NATURE}),
        ('record("name") == candidate("name")', {RuleDep.DESIGNATIONS}),
        (
            'and_(record("ra") > 0, candidate("redshift") > 0)',
            {RuleDep.COORDINATES, RuleDep.REDSHIFT},
        ),
    ],
)
def test_custom_rule_loads_only_referenced_field_groups(expression: str, deps: set[RuleDep]) -> None:
    rule = parse_rules({"custom": {"expression": expression}})[0]
    assert rule.deps() == deps


def test_custom_rule_combines_measurements() -> None:
    rules = parse_rules(
        {
            "custom": {
                "expression": """
                and_(
                    separation(record("ra"), record("dec"), candidate("ra"), candidate("dec")) < 0.5 * arcsec,
                    abs(record("redshift") - candidate("redshift")) <= 0.01,
                    candidate("type") == "G"
                )
            """,
            },
        }
    )
    batch = _batch(
        candidate_ra=np.array([10.0, 10.1, 50.0], dtype=np.float64),
        candidate_redshift=np.array([0.011, 0.01, np.nan], dtype=np.float64),
        candidate_type=np.array(["G", "G", "G"], dtype=np.str_),
    )
    combined, masks = evaluate_rules(batch, [("custom", rules[0])], "and")
    assert combined.tolist() == masks["custom"].tolist() == [True, False, False]


def test_custom_rule_broadcasts_scalar_boolean() -> None:
    rule = parse_rules({"custom": {"expression": "True"}})[0]
    assert rule.evaluate(_batch()).tolist() == [True, True, True]
    empty = np.empty(0, dtype=np.int64)
    assert rule.evaluate(PairBatch(empty, empty)).tolist() == []


def test_custom_rule_exposes_uncertainties_ids_and_names() -> None:
    rule = parse_rules(
        {
            "custom": {
                "expression": """
                and_(
                    record("e_ra") < 0.002,
                    record("e_dec") < 0.002,
                    candidate("e_ra") * deg < 4 * arcsec,
                    candidate("e_dec") * deg < 4 * arcsec,
                    record("redshift_error") == candidate("redshift_error"),
                    record("id") == 1,
                    candidate("pgc") == 2,
                    record("name") == candidate("name")
                )
            """,
            },
        }
    )[0]
    batch = _batch(
        record_name=np.array(["NGC 1", "NGC 2", "NGC 3"], dtype=np.str_),
        candidate_name=np.array(["NGC 4", "NGC 2", "NGC 3"], dtype=np.str_),
    )
    assert rule.evaluate(batch).tolist() == [False, True, False]


def test_custom_rule_supports_upload_functions_and_operators() -> None:
    rule = parse_rules(
        {
            "custom": {
                "expression": 'and_(zfill(record("type"), 2) == "0G", record("redshift") > 10 ** -2)',
            },
        }
    )[0]
    assert rule.evaluate(_batch()).tolist() == [False, False, True]


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        (" ", "invalid syntax"),
        ('record("redshfit") > 0', "unknown record field"),
        ('record("position") == 0', "unknown record field"),
        ('record("claimed_pgc") == 0', "unknown record field"),
        ('pair("same_name")', "unknown function: pair"),
        ('record("z") > 0', "unknown record field"),
        ('record("z_error") > 0', "unknown record field"),
        ('candidate("nature") == "G"', "unknown candidate field"),
        ('record("redshift" + "") > 0', "must be a string literal"),
        ('record("redshift").shape == 0', "Attribute is not allowed"),
        ('record("redshift") > 0 and candidate("redshift") > 0', "BoolOp is not allowed"),
    ],
)
def test_custom_rule_rejects_invalid_expressions(expression: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_rules({"custom": {"expression": expression}})


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ('record("redshift")', "one boolean per"),
        ('record("ra") < 1 * arcsec', "dimensionless"),
        ('separation(record("ra"), candidate("ra")) < arcsec', "missing 2 required positional arguments"),
    ],
)
def test_custom_rule_reports_evaluation_errors(expression: str, message: str) -> None:
    rule = parse_rules({"custom": {"expression": expression}})[0]
    with pytest.raises(formula.ExpressionEvaluationError, match=message):
        rule.evaluate(_batch())


def test_custom_rule_reports_missing_column_at_evaluation() -> None:
    rule = parse_rules({"custom": {"expression": 'record("ra") < 1'}})[0]
    with pytest.raises(formula.ExpressionEvaluationError, match="ra"):
        rule.evaluate(_batch(record_ra=None))


def test_empty_rules_keep_all() -> None:
    batch = _batch()
    mask, per_rule = evaluate_rules(batch, [], "and")
    assert mask.tolist() == [True, True, True]
    assert per_rule == {}
    assert surviving_by_record(batch, mask) == {1: [1, 2], 2: [3]}


def test_accept_mode() -> None:
    assert accept_outcome(0, "no_candidates") == "new"
    assert accept_outcome(0, "exactly_one") is None
    assert accept_outcome(1, "exactly_one") == "existing"
    assert accept_outcome(1, "no_candidates") is None
    assert accept_outcome(0, "both") == "new"
    assert accept_outcome(1, "both") == "existing"
    assert accept_outcome(2, "both") is None


def test_parse_rules() -> None:
    parsed = parse_rules({"within_radius": {"radius_arcsec": 30}, "matching_name": {}, "pvalue": {"min_p": 0.05}})
    assert len(parsed) == 3
    with pytest.raises(ValueError, match="unknown"):
        parse_rules({"missing": {}})
