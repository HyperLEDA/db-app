import numpy as np
import pytest
from astropy import table
from astropy import units as u

from app.tasks.layer2_import_distance import DEFAULT_E_MODULUS, aggregate_direct_distances

_MAG = u.Unit("mag")
_MPC = u.Unit("Mpc")


def _records(
    pgc: list[int],
    method_id: list[str],
    modulus: list[float],
    em_modulus: list[float],
    ep_modulus: list[float],
    scatter: list[float],
    datatype: list[str],
) -> table.QTable:
    return table.QTable(
        {
            "pgc": np.asarray(pgc, dtype=np.int64),
            "method_id": np.asarray(method_id, dtype=str),
            "modulus": u.Quantity(modulus, _MAG),
            "em_modulus": u.Quantity(em_modulus, _MAG),
            "ep_modulus": u.Quantity(ep_modulus, _MAG),
            "scatter": u.Quantity(scatter, _MAG),
            "datatype": np.asarray(datatype, dtype=str),
        }
    )


def _expected(modulus: float, sigma: float) -> tuple[float, float]:
    distance = 10.0 ** ((modulus - 25.0) / 5.0)
    return distance, distance * float(np.sinh((np.log(10.0) / 5.0) * sigma))


def _mpc(value: object) -> float:
    if isinstance(value, u.Quantity):
        return float(value.to_value(_MPC))
    return float(value)


def test_aggregate_excludes_compilation_when_primary_exists_and_uses_max_error() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[1, 1, 1],
            method_id=["TRGB", "TRGB", "TF"],
            modulus=[30.0, 31.0, 32.0],
            em_modulus=[0.2, 0.2, np.nan],
            ep_modulus=[0.2, 0.2, np.nan],
            scatter=[0.1, np.nan, 0.3],
            datatype=["regular", "compilation", "regular"],
        )
    )
    by_method = {str(row["method"]): row for row in aggregated}
    assert set(by_method) == {"TRGB", "TF"}
    trgb_d, trgb_e = _expected(30.0, 0.2)
    tf_d, tf_e = _expected(32.0, 0.3)
    assert _mpc(by_method["TRGB"]["d"]) == pytest.approx(trgb_d)
    assert _mpc(by_method["TRGB"]["e_d"]) == pytest.approx(trgb_e)
    assert _mpc(by_method["TF"]["d"]) == pytest.approx(tf_d)
    assert _mpc(by_method["TF"]["e_d"]) == pytest.approx(tf_e)


def test_aggregate_inverse_variance_averages_modulus() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[7, 7],
            method_id=["SBF", "SBF"],
            modulus=[30.0, 30.4],
            em_modulus=[0.2, 0.4],
            ep_modulus=[0.2, 0.4],
            scatter=[np.nan, np.nan],
            datatype=["regular", "regular"],
        )
    )
    weight_a = 1.0 / 0.2**2
    weight_b = 1.0 / 0.4**2
    mean = (30.0 * weight_a + 30.4 * weight_b) / (weight_a + weight_b)
    sigma = (weight_a + weight_b) ** -0.5
    distance, error = _expected(mean, sigma)
    assert _mpc(aggregated["d"][0]) == pytest.approx(distance)
    assert _mpc(aggregated["e_d"][0]) == pytest.approx(error)
    assert aggregated["d"].unit.is_equivalent(_MPC)


def test_aggregate_uses_scatter_or_default_when_measurement_error_is_missing() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[3, 4],
            method_id=["TRGB", "TRGB"],
            modulus=[28.0, 29.0],
            em_modulus=[np.nan, np.nan],
            ep_modulus=[np.nan, np.nan],
            scatter=[0.25, np.nan],
            datatype=["compilation", "regular"],
        )
    )
    by_pgc = {int(row["pgc"]): row for row in aggregated}
    scatter_d, scatter_e = _expected(28.0, 0.25)
    default_d, default_e = _expected(29.0, float(DEFAULT_E_MODULUS.to_value(_MAG)))
    assert _mpc(by_pgc[3]["d"]) == pytest.approx(scatter_d)
    assert _mpc(by_pgc[3]["e_d"]) == pytest.approx(scatter_e)
    assert _mpc(by_pgc[4]["d"]) == pytest.approx(default_d)
    assert _mpc(by_pgc[4]["e_d"]) == pytest.approx(default_e)


def test_aggregate_ignores_cf4pp_method_rows() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[5],
            method_id=["CF4++"],
            modulus=[30.0],
            em_modulus=[0.2],
            ep_modulus=[0.2],
            scatter=[0.1],
            datatype=["regular"],
        )
    )
    assert len(aggregated) == 0
