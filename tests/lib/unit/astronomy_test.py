import numpy as np
import pytest
from astropy import units as u

from app.lib import astronomy


def test_to_dimensionless_quantity() -> None:
    z = astronomy.to((4195.0 * u.Unit("km/s")) / astronomy.const("c"))
    assert z == pytest.approx(0.013993013793562478)


def test_parse_coordinate_epoch_invalid() -> None:
    with pytest.raises(ValueError, match="Invalid coordinate epoch"):
        astronomy.parse_coordinate_epoch("not-an-epoch")


def test_icrs_to_supergalactic_unit_vectors_are_normalized() -> None:
    vectors = astronomy.icrs_to_supergalactic_unit_vectors(np.array([171.14, 10.0]), np.array([12.67, -40.0]))
    assert vectors.shape == (2, 3)
    assert np.linalg.norm(vectors, axis=1) == pytest.approx([1.0, 1.0])
