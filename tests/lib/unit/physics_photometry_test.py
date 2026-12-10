import numpy as np
import pytest
from astropy import units as u

from app.lib.physics import photometry as phys


def _q(value: float, unit: str | u.Unit) -> u.Quantity:
    return u.Quantity(np.asarray([value], dtype=float), u.Unit(unit) if isinstance(unit, str) else unit)


def _value(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(u.Unit("mag")), dtype=float)[0])


def _a_ebv(photsys: str, filt: str, r_v: str = phys.DEFAULT_R_V) -> float:
    for system, name, _lambda_eff, values in phys.F99_REDDENING_COEFFICIENTS:
        if system == photsys and name == filt:
            return values[r_v]
    raise KeyError(f"missing F99 coefficient for {photsys}/{filt} at R_V={r_v}")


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


# Schlafly & Finkbeiner 2011, Table 6 (2011ApJ...737..103S), R_V=3.1 F99 law.
# ASCII supplement: https://iopscience.iop.org/0004-637X/737/2/103/suppdata/apj398709t6_ascii.txt
@pytest.mark.parametrize(
    ("photsys", "filt", "lambda_eff", "a_ebv"),
    [
        ("Landolt", "U", 3508.2, 4.334),
        ("Landolt", "B", 4329.0, 3.626),
        ("Landolt", "V", 5421.7, 2.742),
        ("Landolt", "R", 6427.8, 2.169),
        ("Landolt", "I", 8048.4, 1.505),
        ("SDSS", "u", 3586.8, 4.239),
        ("SDSS", "g", 4716.7, 3.303),
        ("SDSS", "r", 6165.1, 2.285),
        ("SDSS", "i", 7475.9, 1.698),
        ("SDSS", "z", 8922.9, 1.263),
        ("UKIRT", "J", 12482.9, 0.709),
        ("UKIRT", "K", 21897.7, 0.302),
        ("PS1", "g", 4876.7, 3.172),
        ("DECam", "g", 4796.6, 3.237),
    ],
)
def test_f99_coefficients_match_sf11_table6(
    photsys: str,
    filt: str,
    lambda_eff: float,
    a_ebv: float,
) -> None:
    match = next(
        (row for row in phys.F99_REDDENING_COEFFICIENTS if row[0] == photsys and row[1] == filt),
        None,
    )
    assert match is not None, f"{photsys}/{filt}"
    got_lambda, got_values = match[2], match[3]
    assert got_lambda == pytest.approx(lambda_eff)
    assert got_values[phys.DEFAULT_R_V] == pytest.approx(a_ebv)


# NGC 891: SFD E(B-V) from HyperLEDA fieldapi at (ra, dec) = (35.6392, 42.3492);
# expected A_λ from NED SF11 Galactic extinction table for NGC 891
# (https://ned.ipac.caltech.edu/, SF11 recalibration of SFD98).
# Coefficient looked up from F99_REDDENING_COEFFICIENTS (SF11 Table 6).
_NGC891_EBV_SFD = 0.06495865434408188


@pytest.mark.parametrize(
    ("photsys", "filt", "a_ned"),
    [
        ("Landolt", "U", 0.282),
        ("Landolt", "B", 0.236),
        ("Landolt", "V", 0.178),
        ("Landolt", "R", 0.141),
        ("Landolt", "I", 0.098),
        ("SDSS", "u", 0.275),
        ("SDSS", "g", 0.215),
        ("SDSS", "r", 0.148),
        ("SDSS", "i", 0.110),
        ("SDSS", "z", 0.082),
        ("UKIRT", "J", 0.046),
        ("UKIRT", "H", 0.029),
        ("UKIRT", "K", 0.020),
    ],
)
def test_galactic_extinction_matches_ned_sf11(photsys: str, filt: str, a_ned: float) -> None:
    got = phys.galactic_extinction(
        _q(_NGC891_EBV_SFD, "mag"),
        _q(_a_ebv(photsys, filt), u.dimensionless_unscaled),
    )
    assert _value(got) == pytest.approx(a_ned, abs=0.001), f"NGC 891 {photsys}/{filt}"


# SFD E(B-V) and A_λ from HyperLEDA fieldapi reddening (high-precision check).
@pytest.mark.parametrize(
    ("name", "ebv", "photsys", "filt", "a_lambda"),
    [
        ("NGC 891 Landolt B", 0.06496237218379974, "Landolt", "B", 0.23555356153845786),
        ("NGC 891 SDSS g", 0.06496237218379974, "SDSS", "g", 0.21457071532309055),
        ("NGC 253 SDSS g", 0.018742159008979797, "SDSS", "g", 0.06190535120666027),
        ("NGC 5457 SDSS g", 0.008566027507185936, "SDSS", "g", 0.028293588856235147),
    ],
)
def test_galactic_extinction_matches_sfd_f99(
    name: str,
    ebv: float,
    photsys: str,
    filt: str,
    a_lambda: float,
) -> None:
    got = phys.galactic_extinction(
        _q(ebv, "mag"),
        _q(_a_ebv(photsys, filt), u.dimensionless_unscaled),
    )
    assert _value(got) == pytest.approx(a_lambda, rel=1e-9), name


# HyperLEDA Bottinelli A_i,B (object pages / homogenized catalog) scaled with
# SF11 Table 6 A_λ/E(B-V) relative to Landolt B = 3.626.
# Expected A_i,λ values are the published HyperLEDA ai times the SF11 ratio.
@pytest.mark.parametrize(
    ("name", "ai_b", "photsys", "filt", "expected"),
    [
        ("NGC 891 Landolt B", 0.85, "Landolt", "B", 0.85),
        ("NGC 891 Landolt V", 0.85, "Landolt", "V", 0.6427744070601213),
        ("NGC 891 SDSS g", 0.85, "SDSS", "g", 0.7742829564258136),
        ("NGC 5457 Landolt B", 0.03, "Landolt", "B", 0.03),
        ("NGC 5457 SDSS g", 0.03, "SDSS", "g", 0.027327633756205186),
    ],
)
def test_internal_extinction_in_band(
    name: str,
    ai_b: float,
    photsys: str,
    filt: str,
    expected: float,
) -> None:
    got = phys.internal_extinction_in_band(
        _q(ai_b, "mag"),
        _q(_a_ebv(photsys, filt), u.dimensionless_unscaled),
    )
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
