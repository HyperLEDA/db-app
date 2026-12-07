import math

import pytest
from astropy import table

from app.tasks import layer2_import_corrected_photometry


def _row(
    *,
    mag: float = 15.0,
    ebv: float | None = 0.1,
    a_ebv: float | None = 3.303,
    t: float | None = 5.0,
    a25: float | None = 20.0,
    b25: float | None = 10.0,
    band: str = "g",
) -> table.QTable:
    return table.QTable(
        {
            "pgc": [1],
            "band": [band],
            "mag": [mag],
            "e_mag": [0.05],
            "ebv": [ebv],
            "t": [t],
            "a25": [a25],
            "b25": [b25],
            "a_ebv": [a_ebv],
        }
    )


def test_bottinelli_missing_inputs() -> None:
    assert layer2_import_corrected_photometry.bottinelli_ai(None, 20.0, 10.0) is None
    assert layer2_import_corrected_photometry.bottinelli_ai(5.0, None, 10.0) is None
    assert layer2_import_corrected_photometry.bottinelli_ai(5.0, 20.0, 0.0) is None


def test_bottinelli_early_type_is_zero() -> None:
    assert layer2_import_corrected_photometry.bottinelli_ai(-5.1, 20.0, 10.0) == 0.0


def test_bottinelli_clamps_negative() -> None:
    ai = layer2_import_corrected_photometry.bottinelli_ai(5.0, 5.0, 10.0)
    assert ai == 0.0


def test_bottinelli_edge_on_is_positive() -> None:
    ai = layer2_import_corrected_photometry.bottinelli_ai(5.0, 20.0, 10.0)
    assert ai is not None
    assert ai > 0.0


def test_correct_photometry_scales_internal_extinction() -> None:
    ai_b = layer2_import_corrected_photometry.bottinelli_ai(5.0, 20.0, 10.0)
    assert ai_b is not None
    a_ebv = 1.813
    ebv = 0.2
    mag = 14.0
    corrected = layer2_import_corrected_photometry.correct_photometry(
        _row(mag=mag, ebv=ebv, a_ebv=a_ebv, t=5.0, a25=20.0, b25=10.0)
    )
    expected = mag - a_ebv * ebv - ai_b * a_ebv / layer2_import_corrected_photometry.LANDOLT_B_A_EBV
    assert float(corrected["mag"][0]) == pytest.approx(expected)
    assert float(corrected["e_mag"][0]) == pytest.approx(0.05)


def test_correct_photometry_skips_missing_coefficient_or_internal() -> None:
    rows = table.QTable(
        {
            "pgc": [1, 1],
            "band": ["B", "g"],
            "mag": [16.0, 12.0],
            "e_mag": [0.05, 0.05],
            "ebv": [0.1, 0.2],
            "t": [5.0, float("nan")],
            "a25": [20.0, float("nan")],
            "b25": [10.0, float("nan")],
            "a_ebv": [float("nan"), 3.303],
        }
    )
    corrected = layer2_import_corrected_photometry.correct_photometry(rows)
    assert len(corrected) == 0


def test_correct_photometry_empty() -> None:
    corrected = layer2_import_corrected_photometry.correct_photometry(table.QTable())
    assert len(corrected) == 0
    assert math.isfinite(layer2_import_corrected_photometry.LANDOLT_B_A_EBV)


def test_correct_photometry_skips_unphysical_corrected_mag() -> None:
    rows = table.QTable(
        {
            "pgc": [6892005, 6892005],
            "band": ["u", "z"],
            "mag": [22.770195, 17.013554],
            "e_mag": [0.29123423, 0.01606007],
            "ebv": [15.513574, 15.513574],
            "t": [5.0, 5.0],
            "a25": [20.0, 20.0],
            "b25": [10.0, 10.0],
            "a_ebv": [4.239, 1.263],
        }
    )
    corrected = layer2_import_corrected_photometry.correct_photometry(rows)
    assert list(corrected["band"]) == ["z"]
    ai_b = layer2_import_corrected_photometry.bottinelli_ai(5.0, 20.0, 10.0)
    assert ai_b is not None
    assert float(corrected["mag"][0]) == pytest.approx(
        17.013554 - 1.263 * 15.513574 - ai_b * 1.263 / layer2_import_corrected_photometry.LANDOLT_B_A_EBV
    )


def test_correct_photometry_allows_zero_internal_for_early_type() -> None:
    corrected = layer2_import_corrected_photometry.correct_photometry(
        _row(mag=14.0, ebv=0.2, a_ebv=1.813, t=-5.1, a25=20.0, b25=10.0)
    )
    assert float(corrected["mag"][0]) == pytest.approx(14.0 - 1.813 * 0.2)
