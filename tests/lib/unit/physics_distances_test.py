import numpy as np
import pytest
from astropy import units as u

from app.lib.physics import distances as phys


def _q(value: float | list[float], unit: str | u.Unit) -> u.Quantity:
    unit = u.Unit(unit) if isinstance(unit, str) else unit
    return u.Quantity(np.asarray(value, dtype=float), unit)


def _mpc(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(u.Unit("Mpc")), dtype=float).reshape(-1)[0])


# Published distance moduli and the Mpc distances they imply via d = 10**((μ-25)/5).
# LMC: Pietrzyński et al. 2019, Nature 567, 200 (eclipsing binaries).
# M31 / NGC 4258 / M87: de Grijs & Bono 2020, ApJS 246, 3, Table 3.
# M81: Freedman et al. 2001, ApJ 553, 47 (NED-1D entry μ=27.80 → 3.63 Mpc).
@pytest.mark.parametrize(
    ("name", "modulus", "distance_mpc"),
    [
        ("LMC", 18.477, 0.04959),
        ("M31", 24.45, 0.776),
        ("M81", 27.80, 3.63),
        ("NGC 4258", 29.29, 7.21),
        ("M87", 31.03, 16.07),
    ],
)
def test_modulus_to_distance_matches_published(name: str, modulus: float, distance_mpc: float) -> None:
    distance, e_distance = phys.modulus_to_distance(_q(modulus, "mag"), _q(0.0, "mag"))
    assert distance.unit.is_equivalent(u.Unit("Mpc"))
    assert e_distance.unit.is_equivalent(u.Unit("Mpc"))
    assert _mpc(distance) == pytest.approx(distance_mpc, rel=1e-3), name
    assert _mpc(e_distance) == pytest.approx(0.0, abs=1e-12), name


def test_modulus_to_distance_error_uses_sinh() -> None:
    distance, e_distance = phys.modulus_to_distance(_q(30.0, "mag"), _q(0.2, "mag"))
    expected_d = 10.0 ** ((30.0 - 25.0) / 5.0)
    expected_e = expected_d * float(np.sinh((np.log(10.0) / 5.0) * 0.2))
    assert _mpc(distance) == pytest.approx(expected_d)
    assert _mpc(e_distance) == pytest.approx(expected_e)


def test_modulus_sigma_is_max_of_mean_error_and_scatter() -> None:
    sigma = phys.modulus_sigma(
        _q([0.2, 0.1], "mag"),
        _q([0.4, 0.1], "mag"),
        _q([0.1, 0.3], "mag"),
    )
    values = np.asarray(sigma.to_value(u.Unit("mag")), dtype=float)
    assert sigma.unit.is_equivalent(u.Unit("mag"))
    assert values[0] == pytest.approx(0.3)
    assert values[1] == pytest.approx(0.3)
