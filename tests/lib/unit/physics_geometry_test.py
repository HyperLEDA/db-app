import numpy as np
import pytest
from astropy import units as u

from app.lib.physics import geometry as phys

_DEG = u.Unit("deg")


def _deg(value: float | list[float]) -> u.Quantity:
    return u.Quantity(np.asarray(value, dtype=float), _DEG)


def _equal_errors(pa: u.Quantity) -> u.Quantity:
    return u.Quantity(np.ones(np.shape(pa)), _DEG)


def _pa(quantity: u.Quantity) -> float:
    return float(np.asarray(quantity.to_value(_DEG), dtype=float).reshape(-1)[0])


# HyperLEDA layer2.geometry pa25 for well-known galaxies (single measurement → mean = PA).
# http://leda.univ-lyon1.fr/ledacat.cgi?o=ngc+891
@pytest.mark.parametrize(
    ("name", "pa25"),
    [
        ("NGC 891", 22.0),
        ("NGC 224", 35.0),
        ("NGC 253", 52.48),
    ],
)
def test_circular_mean_pa_identity_on_hyperleda_pa25(name: str, pa25: float) -> None:
    pa = _deg(pa25)
    mean = phys.circular_mean_pa(pa, e_pa=_equal_errors(pa))
    assert mean.unit.is_equivalent(_DEG)
    assert _pa(mean) == pytest.approx(pa25), name


def test_circular_mean_pa_wraps_across_180() -> None:
    pa = _deg([10.0, 170.0])
    mean = phys.circular_mean_pa(pa, e_pa=_equal_errors(pa))
    assert _pa(mean) == pytest.approx(0.0, abs=1e-9)


def test_circular_mean_pa_averages_aligned_angles() -> None:
    pa = _deg([20.0, 40.0])
    mean = phys.circular_mean_pa(pa, e_pa=_equal_errors(pa))
    assert _pa(mean) == pytest.approx(30.0)


def test_circular_mean_pa_folds_negative_into_range() -> None:
    pa = _deg([-10.0])
    mean = phys.circular_mean_pa(pa, e_pa=_equal_errors(pa))
    assert _pa(mean) == pytest.approx(170.0)


def test_circular_mean_pa_respects_errors() -> None:
    pa = _deg([20.0, 40.0])
    # σ=1 and σ=1/√3 → weights 1 and 3; pulls toward 40°.
    mean = phys.circular_mean_pa(pa, e_pa=_deg([1.0, 1.0 / np.sqrt(3.0)]))
    assert _pa(mean) == pytest.approx(35.0, abs=0.2)
    assert _pa(mean) > 30.0
