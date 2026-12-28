from collections.abc import Callable
from typing import Any

import numpy as np
import pydantic
import pytest
from astropy import coordinates
from astropy import units as u

from app.lib import formula, structured_upload_formula


def test_parse_validation_and_helpers() -> None:
    assert structured_upload_formula.referenced_columns(structured_upload_formula.parse('col("ra") + 1 * arcmin')) == {
        "ra"
    }
    with pytest.raises(formula.ExpressionSyntaxError, match="quotes for a string literal"):
        formula.parse("not_a_column + 1")
    assert formula.validate_expression("   ") == []
    with pytest.raises(formula.ExpressionSyntaxError, match="unknown function: col"):
        formula.parse('col("ra")')
    multiline = structured_upload_formula.parse('"SDSS J"\n+ zfill(str(floor(col("ra") / deg / 15)), 2)')
    assert structured_upload_formula.referenced_columns(multiline) == {"ra"}
    columns = {"ra": formula.column_quantity(195.0, "deg")}
    assert formula.value_to_str(formula.evaluate(multiline, {"col": columns})) == "SDSS J13"

    class Model(pydantic.BaseModel):
        source: structured_upload_formula.ExpressionStr

    with pytest.raises(pydantic.ValidationError):
        Model(source="col(")

    value = formula.column_quantity(12.5, "mag")
    assert value.unit == u.Unit("") and value.value == pytest.approx(12.5)
    help_text = structured_upload_formula.expression_syntax_help()
    assert "`deg`" in help_text and '`col("name")`' in help_text and "`where(cond, then, else)`" in help_text
    assert 'col("name")' not in formula.expression_syntax_help()


def test_evaluate_uses_the_same_field_lookup_for_columns_and_record_fields() -> None:
    fields = {"z": np.array([0.01, 0.02])}
    upload = structured_upload_formula.parse('col("z") > 0.01')
    crossmatch = formula.parse('record("z") > 0.01', lookup_fields={"record": fields.keys()})

    assert upload.referenced_fields == {("col", "z")}
    assert crossmatch.referenced_fields == {("record", "z")}
    assert np.array_equal(
        formula.evaluate(upload, {"col": fields}),
        formula.evaluate(crossmatch, {"record": fields}),
    )


@pytest.mark.parametrize(
    ("source", "columns", "check"),
    [
        ("2 * deg", {}, lambda r: r.to(u.Unit("arcmin")).value == pytest.approx(120)),
        ('col("ra")', {"ra": ("arcmin", 60.0)}, lambda r: r.to(u.Unit("deg")).value == pytest.approx(1)),
        ("sin(90 * deg)", {}, lambda r: r.to(u.Unit("")).value == pytest.approx(1)),
        ('where(col("v") > 0, col("v"), 0)', {"v": ("", 3.0)}, lambda r: r.value == pytest.approx(3)),
        ('"NGC 1"', {}, lambda r: r == "NGC 1"),
        ("str(2 * deg)", {}, lambda r: formula.value_to_str(r) == "2"),
    ],
)
def test_evaluate_cases(source: str, columns: dict[str, tuple[str, float]], check: Callable[[Any], bool]) -> None:
    namespace = {name: formula.column_quantity(value, unit) for name, (unit, value) in columns.items()}
    assert check(formula.evaluate(structured_upload_formula.parse(source), {"col": namespace}))


def _run(source: str, columns: dict[str, tuple[str, Any]] | None = None) -> Any:
    namespace = {name: formula.column_quantity(value, unit) for name, (unit, value) in (columns or {}).items()}
    return formula.evaluate(structured_upload_formula.parse(source), {"col": namespace})


def test_separation_handles_units_wraparound_and_missing_coordinates() -> None:
    result = _run(
        'separation(col("ra"), 0, 0.1 * deg, 0)',
        {"ra": ("deg", [359.9, 0.1, np.nan])},
    )
    assert result.to_value(u.Unit("deg"))[:2] == pytest.approx([0.2, 0])
    assert _run(
        'isfinite(separation(col("ra"), 0, 0.1 * deg, 0))',
        {"ra": ("deg", [359.9, np.nan])},
    ).tolist() == [True, False]


def test_chi_squared_functions_handle_units_broadcasting_and_invalid_values() -> None:
    residuals = _run(
        'chi_squared_term(col("residual"), 1 * arcsec, col("uncertainty"))',
        {"residual": ("arcsec", [2, 2]), "uncertainty": ("deg", [1 / 3600, 0])},
    )
    np.testing.assert_allclose(residuals, [2, np.nan])

    coordinates = _run(
        'coordinates_chi_squared(col("ra"), col("dec"), 3 * arcsec, 3 * arcsec, 0, 0, 3 * arcsec, 3 * arcsec)',
        {"ra": ("deg", [359.999, 0]), "dec": ("deg", [0, 91])},
    )
    np.testing.assert_allclose(coordinates, [0.72, np.nan])

    probabilities = _run('chi_squared_sf(2, col("dof"))', {"dof": ("", [0, 1, 2, 3, 1.5, 4])})
    np.testing.assert_allclose(probabilities, [np.nan, 0.1572992071, 0.3678794412, 0.5724067045, np.nan, np.nan])


TEXT = {"t": ("", ["E", "S0", "Sb", "E"]), "name": ("", ["NGC 1", " ngc 22 ", "IC 5", "NGC 100"])}
TEXT_UNIT = {"t": ("hourangle", ["E", "S0", "Sb", "E"])}
NUMS = {"v": ("", [1.0, -2.0, 3.0, 0.0])}


@pytest.mark.parametrize(
    ("source", "columns", "expected"),
    [
        ('col("t") == "E"', TEXT, [True, False, False, True]),
        ('col("t") == "E"', TEXT_UNIT, [True, False, False, True]),
        ('col("t") != "E"', TEXT_UNIT, [False, True, True, False]),
        ('"E" == col("t")', TEXT_UNIT, [True, False, False, True]),
        ('and_(col("v") > 0, col("v") < 3)', NUMS, [True, False, False, False]),
        ('and_(col("v") > -5, col("v") < 3, col("v") != 0)', NUMS, [True, True, False, False]),
        ('or_(col("v") > 2, col("v") < 0)', NUMS, [False, True, True, False]),
        ('not_(col("v") > 0)', NUMS, [False, True, False, True]),
        ('isin(col("t"), "E", "Sb")', TEXT_UNIT, [True, False, True, True]),
        ('isin(col("v"), 1, 3)', NUMS, [True, False, True, False]),
        ('isin(col("v"), 1000 * unit("m") / unit("km"))', NUMS, [True, False, False, False]),
        ('contains(col("name"), "NGC")', TEXT, [True, False, False, True]),
        ('startswith(col("name"), "IC")', TEXT, [False, False, True, False]),
        ('endswith(col("name"), "1")', TEXT, [True, False, False, False]),
    ],
)
def test_boolean_results(source: str, columns: dict[str, tuple[str, Any]], expected: list[bool]) -> None:
    assert _run(source, columns).tolist() == expected


@pytest.mark.parametrize(
    ("source", "columns", "expected"),
    [
        ('upper(col("name"))', TEXT, ["NGC 1", " NGC 22 ", "IC 5", "NGC 100"]),
        ('lower(col("name"))', TEXT, ["ngc 1", " ngc 22 ", "ic 5", "ngc 100"]),
        ('strip(col("name"))', TEXT, ["NGC 1", "ngc 22", "IC 5", "NGC 100"]),
        ('replace(col("name"), "NGC", "N")', TEXT, ["N 1", " ngc 22 ", "IC 5", "N 100"]),
        ('slice(col("name"), 0, 3)', TEXT, ["NGC", " ng", "IC ", "NGC"]),
        ('slice(col("name"), 4, 10)', TEXT, ["1", " 22 ", "", "100"]),
        ('"X" + slice(col("name"), 0, 2) + col("t")', TEXT_UNIT | TEXT, ["XNGE", "X nS0", "XICSb", "XNGE"]),
        ('zfill(slice(col("name"), 4, 10), 4)', TEXT, ["0001", " 22 ", "0000", "0100"]),
        (
            'normalize_name(col("name"))',
            {"name": ("", ["ngc905", "ESO104-044", " NGC 905 ", "unknown xyz"])},
            ["NGC 905", "ESO 104-44", "NGC 905", "unknown xyz"],
        ),
    ],
)
def test_string_results(source: str, columns: dict[str, tuple[str, Any]], expected: list[str]) -> None:
    assert _run(source, columns).tolist() == expected


def test_string_scalars_and_numbers() -> None:
    assert _run('upper("ngc")') == "NGC"
    assert _run('normalize_name("ngc905")') == "NGC 905"
    assert bool(_run('contains("NGC 1", "GC")'))
    length = _run('len(col("name"))', TEXT)
    assert length.unit == u.Unit("") and length.value.tolist() == [5, 8, 4, 7]
    assert _run('find(col("name"), "C")', TEXT).value.tolist() == [2, -1, 1, 2]
    parsed = _run('num(col("name"))', {"name": ("", ["1", "22", "3.5"])})
    assert parsed.unit == u.Unit("") and parsed.value.tolist() == [1.0, 22.0, 3.5]
    assert _run('num("2.5") * deg').to(u.Unit("deg")).value == pytest.approx(2.5)
    with pytest.raises(formula.ExpressionEvaluationError):
        _run('num(col("name"))', TEXT)


def test_select_numeric_text_and_units() -> None:
    result = _run('select(col("v") > 2, 10, col("v") < 0, 20, 0)', NUMS)
    assert result.unit == u.Unit("") and result.value.tolist() == [0, 20, 10, 0]

    labelled = _run('select(col("t") == "E", "elliptical", col("t") == "S0", "lenticular", "other")', TEXT)
    assert labelled.tolist() == ["elliptical", "lenticular", "other", "elliptical"]
    labelled_unit = _run('select(col("t") == "E", "elliptical", "other")', TEXT_UNIT)
    assert labelled_unit.tolist() == ["elliptical", "other", "other", "elliptical"]

    aligned = _run('select(col("v") > 2, 1 * deg, col("v") < 0, 60 * arcmin, 30 * arcmin)', NUMS)
    assert aligned.unit == u.Unit("deg")
    assert aligned.value.tolist() == pytest.approx([0.5, 1.0, 1.0, 0.5])

    with pytest.raises(formula.ExpressionEvaluationError):
        _run('select(col("v") > 0, 1)', NUMS)


def test_math_helpers_keep_units() -> None:
    columns = {"x": ("deg", [-1.26, 2.5, 3.14159])}
    assert _run('abs(col("x"))', columns).value.tolist() == pytest.approx([1.26, 2.5, 3.14159])
    assert _run('abs(col("x"))', columns).unit == u.Unit("deg")
    assert _run('floor(col("x"))', columns).value.tolist() == [-2, 2, 3]
    assert _run('ceil(col("x"))', columns).value.tolist() == [-1, 3, 4]
    rounded = _run('round(col("x"), 1)', columns)
    assert rounded.unit == u.Unit("deg") and rounded.value.tolist() == pytest.approx([-1.3, 2.5, 3.1])
    assert _run("abs(-3)").value == 3


def test_new_functions_in_help() -> None:
    help_text = formula.expression_syntax_help()
    for name in (
        "select",
        "isin",
        "contains",
        "and_",
        "or_",
        "not_",
        "slice",
        "zfill",
        "num",
        "normalize_name",
        "round",
        "to_icrs_ra",
        "to_icrs_dec",
        "to_heliocentric_cz",
    ):
        assert f"`{name}(" in help_text


def _assert_icrs_matches(ra_icrs: u.Quantity, dec_icrs: u.Quantity, expected: coordinates.SkyCoord) -> None:
    expected_ra: u.Quantity = expected.ra
    expected_dec: u.Quantity = expected.dec
    assert ra_icrs.unit == u.Unit("deg") and dec_icrs.unit == u.Unit("deg")
    ra_values = np.asarray(ra_icrs.to_value(u.Unit("deg")), dtype=float).reshape(-1)
    dec_values = np.asarray(dec_icrs.to_value(u.Unit("deg")), dtype=float).reshape(-1)
    assert ra_values.tolist() == pytest.approx(
        np.asarray(expected_ra.to_value(u.Unit("deg")), dtype=float).reshape(-1).tolist()
    )
    assert dec_values.tolist() == pytest.approx(
        np.asarray(expected_dec.to_value(u.Unit("deg")), dtype=float).reshape(-1).tolist()
    )


_B1950_RA_H = [3.9759169, 0.6666907, 23.9569505]
_B1950_DEC = [-62.61174, 40.9951518, 0.4233022]
_FRAME_LON = [120.0, 208.711]
_FRAME_LAT = [41.0, 4.33]


def _expected_icrs(lon: list[float], lat: list[float], frame: str) -> coordinates.SkyCoord:
    if frame == "fk4":
        return coordinates.SkyCoord(
            ra=np.asarray(lon) * u.Unit("hourangle"),
            dec=np.asarray(lat) * u.Unit("deg"),
            frame=coordinates.FK4(equinox="B1950"),
        ).icrs
    if frame == "j2000":
        return coordinates.SkyCoord(
            ra=np.asarray(lon) * u.Unit("deg"),
            dec=np.asarray(lat) * u.Unit("deg"),
            frame=coordinates.FK5(equinox="J2000"),
        ).icrs
    return coordinates.SkyCoord(
        l=np.asarray(lon) * u.Unit("deg"),
        b=np.asarray(lat) * u.Unit("deg"),
        frame="galactic",
    ).icrs


@pytest.mark.parametrize(
    ("ra_source", "dec_source", "columns", "lon", "lat", "expected_frame"),
    [
        (
            'to_icrs_ra(col("ra"), col("dec"), "B1950")',
            'to_icrs_dec(col("ra"), col("dec"), "B1950")',
            {"ra": ("hourangle", _B1950_RA_H), "dec": ("deg", _B1950_DEC)},
            _B1950_RA_H,
            _B1950_DEC,
            "fk4",
        ),
        (
            'to_icrs_ra(col("ra"), col("dec"), "b1950")',
            'to_icrs_dec(col("ra"), col("dec"), "b1950")',
            {"ra": ("h", _B1950_RA_H), "dec": ("deg", _B1950_DEC)},
            _B1950_RA_H,
            _B1950_DEC,
            "fk4",
        ),
        (
            'to_icrs_ra(3.9759169 * 15 * deg, -62.61174 * deg, "fk4")',
            'to_icrs_dec(3.9759169 * 15 * deg, -62.61174 * deg, "fk4")',
            {},
            [3.9759169],
            [-62.61174],
            "fk4",
        ),
        (
            'to_icrs_ra(col("lon"), col("lat"), "galactic")',
            'to_icrs_dec(col("lon"), col("lat"), "galactic")',
            {"lon": ("deg", _FRAME_LON), "lat": ("deg", _FRAME_LAT)},
            _FRAME_LON,
            _FRAME_LAT,
            "galactic",
        ),
        (
            'to_icrs_ra(col("lon"), col("lat"), "J2000")',
            'to_icrs_dec(col("lon"), col("lat"), "J2000")',
            {"lon": ("deg", _FRAME_LON), "lat": ("deg", _FRAME_LAT)},
            _FRAME_LON,
            _FRAME_LAT,
            "j2000",
        ),
    ],
)
def test_to_icrs_from_frames(
    ra_source: str,
    dec_source: str,
    columns: dict[str, tuple[str, list[float]]],
    lon: list[float],
    lat: list[float],
    expected_frame: str,
) -> None:
    _assert_icrs_matches(
        _run(ra_source, columns),
        _run(dec_source, columns),
        _expected_icrs(lon, lat, expected_frame),
    )


@pytest.mark.parametrize(
    ("source", "columns", "match"),
    [
        (
            'to_icrs_ra(col("ra"), col("dec"), "B1950")',
            {"ra": ("", ["00 02 08.4"]), "dec": ("", ["+16 35 13"])},
            "parse with to_deg",
        ),
        ('to_icrs_ra(120 * deg, 41 * deg, "not-a-frame")', None, "unknown coordinate frame"),
        (
            'to_heliocentric_cz(429 * unit("km/s"), 10 * deg, 20 * deg, "not-a-frame")',
            None,
            "unknown velocity frame",
        ),
    ],
)
def test_frame_conversion_errors(
    source: str,
    columns: dict[str, tuple[str, list[str]]] | None,
    match: str,
) -> None:
    with pytest.raises(formula.ExpressionEvaluationError, match=match):
        _run(source, columns)


@pytest.mark.parametrize(
    ("source", "columns", "expected"),
    [
        (
            'to_heliocentric_cz(col("cz"), col("ra"), col("dec"), "lsr")',
            {
                "cz": ("km/s", [429.0]),
                "ra": ("deg", [207.88916666666663]),
                "dec": ("deg", [0.66]),
            },
            [421.0412594244355],
        ),
        (
            'to_heliocentric_cz(col("cz"), col("ra"), col("dec"), "heliocentric")',
            {
                "cz": ("km/s", [528.0]),
                "ra": ("deg", [207.88916666666663]),
                "dec": ("deg", [0.66]),
            },
            [528.0],
        ),
    ],
)
def test_to_heliocentric_cz_inverts_frame_correction(
    source: str,
    columns: dict[str, tuple[str, list[float]]],
    expected: list[float],
) -> None:
    helio = _run(source, columns)
    assert helio.unit == u.Unit("km/s")
    assert helio.value.tolist() == pytest.approx(expected)
