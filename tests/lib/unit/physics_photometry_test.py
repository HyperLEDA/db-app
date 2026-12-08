import numpy as np
import pytest
from astropy import units as u

from app.lib.physics import photometry as phys


def _q(value: float, unit: str | u.Unit) -> u.Quantity:
    return u.Quantity(np.asarray([value], dtype=float), u.Unit(unit) if isinstance(unit, str) else unit)


def _value(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(u.Unit("mag")), dtype=float)[0])


# HyperLEDA homogenized (t, logr25, ai) from object pages such as
# http://leda.univ-lyon1.fr/ledacat.cgi?o=ngc+891 (legacy host currently down;
# values from cached excerpts). Axis ratio R = 10**logr25.
@pytest.mark.parametrize(
    ("name", "t", "logr25", "ai"),
    [
        ("NGC 891", 3.1, 0.63, 0.85),
        ("NGC 5457", 5.9, 0.02, 0.03),
        ("NGC 4257", 1.6, 0.43, 0.44),
        ("NGC 4290", 2.5, 0.17, 0.24),
        ("NGC 4907", 2.7, 0.04, 0.06),
        ("NGC 4747", 7.3, 0.32, 0.58),
        ("NGC 4555", -4.8, 0.13, 0.00),
        ("NGC 4563", -5.0, 0.15, 0.00),
    ],
)
def test_bottinelli_ai_matches_hyperleda(name: str, t: float, logr25: float, ai: float) -> None:
    ratio = 10.0**logr25
    got = phys.bottinelli_ai(
        _q(t, u.dimensionless_unscaled),
        _q(ratio, "arcsec"),
        _q(1.0, "arcsec"),
    )
    assert got.unit.is_equivalent(u.Unit("mag"))
    assert _value(got) == pytest.approx(ai, abs=0.01), name


def test_bottinelli_ai_invalid_inputs_are_nan() -> None:
    got = phys.bottinelli_ai(
        u.Quantity([5.0, 5.0, 5.0], u.dimensionless_unscaled),
        u.Quantity([20.0, float("nan"), 20.0], u.Unit("arcsec")),
        u.Quantity([10.0, 10.0, 0.0], u.Unit("arcsec")),
    )
    values = np.asarray(got.to_value(u.Unit("mag")), dtype=float)
    assert values[0] > 0.0
    assert np.isnan(values[1])
    assert np.isnan(values[2])


# SFD E(B-V) and Fitzpatrick R_V=3.1 A_λ from HyperLEDA fieldapi reddening.
@pytest.mark.parametrize(
    ("name", "ebv", "a_ebv", "a_lambda"),
    [
        ("NGC 891 Landolt B", 0.06496237218379974, 3.626, 0.23555356153845786),
        ("NGC 891 SDSS g", 0.06496237218379974, 3.303, 0.21457071532309055),
        ("NGC 253 SDSS g", 0.018742159008979797, 3.303, 0.06190535120666027),
        ("NGC 5457 SDSS g", 0.008566027507185936, 3.303, 0.028293588856235147),
    ],
)
def test_galactic_extinction_matches_sfd_f99(name: str, ebv: float, a_ebv: float, a_lambda: float) -> None:
    got = phys.galactic_extinction(_q(ebv, "mag"), _q(a_ebv, u.dimensionless_unscaled))
    assert _value(got) == pytest.approx(a_lambda, rel=1e-9), name


# HyperLEDA ai (B) scaled with Landolt/SDSS F99 A/E(B-V).
@pytest.mark.parametrize(
    ("name", "ai_b", "a_ebv", "expected"),
    [
        ("NGC 891 Landolt B", 0.85, 3.626, 0.85),
        ("NGC 891 Landolt V", 0.85, 2.742, 0.85 * 2.742 / 3.626),
        ("NGC 891 SDSS g", 0.85, 3.303, 0.85 * 3.303 / 3.626),
        ("NGC 5457 Landolt B", 0.03, 3.626, 0.03),
    ],
)
def test_internal_extinction_in_band(name: str, ai_b: float, a_ebv: float, expected: float) -> None:
    got = phys.internal_extinction_in_band(_q(ai_b, "mag"), _q(a_ebv, u.dimensionless_unscaled))
    assert _value(got) == pytest.approx(expected, rel=1e-9), name


# Full correction using HyperLEDA bt, ag, t, logr25 → btc (B band, A/E(B-V)=3.626).
@pytest.mark.parametrize(
    ("name", "bt", "ag", "t", "logr25", "btc"),
    [
        ("NGC 5457", 8.36, 0.04, 5.9, 0.02, 8.29),
        ("NGC 891", 10.84, 0.28, 3.1, 0.63, 9.70),
    ],
)
def test_correct_photometry_matches_hyperleda_btc(
    name: str,
    bt: float,
    ag: float,
    t: float,
    logr25: float,
    btc: float,
) -> None:
    a_ebv = phys.LANDOLT_B_A_EBV
    got = phys.correct_photometry(
        _q(bt, "mag"),
        _q(ag / a_ebv, "mag"),
        _q(a_ebv, u.dimensionless_unscaled),
        _q(t, u.dimensionless_unscaled),
        _q(10.0**logr25, "arcsec"),
        _q(1.0, "arcsec"),
    )
    assert _value(got) == pytest.approx(btc, abs=0.03), name


def test_correct_photometry_invalid_inputs_are_nan() -> None:
    got = phys.correct_photometry(
        u.Quantity([14.0, 14.0, 14.0], u.Unit("mag")),
        u.Quantity([0.2, 0.2, float("nan")], u.Unit("mag")),
        u.Quantity([1.813, 1.813, 1.813], u.dimensionless_unscaled),
        u.Quantity([5.0, float("nan"), 5.0], u.dimensionless_unscaled),
        u.Quantity([20.0, 20.0, 20.0], u.Unit("arcsec")),
        u.Quantity([10.0, 10.0, 10.0], u.Unit("arcsec")),
    )
    values = np.asarray(got.to_value(u.Unit("mag")), dtype=float)
    assert np.isfinite(values[0])
    assert np.isnan(values[1])
    assert np.isnan(values[2])


def test_correct_photometry_unphysical_corrected_mag_is_nan() -> None:
    got = phys.correct_photometry(
        u.Quantity([22.770195, 17.013554], u.Unit("mag")),
        u.Quantity([15.513574, 15.513574], u.Unit("mag")),
        u.Quantity([4.239, 1.263], u.dimensionless_unscaled),
        u.Quantity([5.0, 5.0], u.dimensionless_unscaled),
        u.Quantity([20.0, 20.0], u.Unit("arcsec")),
        u.Quantity([10.0, 10.0], u.Unit("arcsec")),
    )
    values = np.asarray(got.to_value(u.Unit("mag")), dtype=float)
    assert np.isnan(values[0])
    assert np.isfinite(values[1])


def test_correct_photometry_early_type_zero_internal() -> None:
    got = phys.correct_photometry(
        _q(14.0, "mag"),
        _q(0.2, "mag"),
        _q(1.813, u.dimensionless_unscaled),
        _q(-5.1, u.dimensionless_unscaled),
        _q(20.0, "arcsec"),
        _q(10.0, "arcsec"),
    )
    assert _value(got) == pytest.approx(14.0 - 1.813 * 0.2)


def test_landolt_b_coefficient() -> None:
    assert phys.LANDOLT_B_A_EBV == pytest.approx(3.626)
