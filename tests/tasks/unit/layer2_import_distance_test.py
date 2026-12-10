import numpy as np
import pytest
from astropy import table
from astropy import units as u

from app.tasks.layer2_import_distance import (
    CF4PP_METHOD,
    DEFAULT_E_MODULUS,
    TRGB_METHOD,
    aggregate_direct_distances,
    select_preferred_distances,
)

_MAG = u.Unit("mag")
_MPC = u.Unit("Mpc")


def _records(
    pgc: list[int],
    method_id: list[str],
    modulus: list[float],
    em_modulus: list[float],
    ep_modulus: list[float],
    datatype: list[str],
) -> table.QTable:
    return table.QTable(
        {
            "pgc": np.asarray(pgc, dtype=np.int64),
            "method_id": np.asarray(method_id, dtype=str),
            "modulus": u.Quantity(modulus, _MAG),
            "em_modulus": u.Quantity(em_modulus, _MAG),
            "ep_modulus": u.Quantity(ep_modulus, _MAG),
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


def test_aggregate_excludes_compilation_when_primary_exists() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[1, 1, 1],
            method_id=["TRGB", "TRGB", "TF"],
            modulus=[30.0, 31.0, 32.0],
            em_modulus=[0.2, 0.2, np.nan],
            ep_modulus=[0.2, 0.2, np.nan],
            datatype=["regular", "compilation", "regular"],
        )
    )
    by_method = {str(row["method"]): row for row in aggregated}
    assert set(by_method) == {"TRGB", "TF"}
    trgb_d, trgb_e = _expected(30.0, 0.2)
    tf_d, tf_e = _expected(32.0, float(DEFAULT_E_MODULUS.to_value(_MAG)))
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


def test_aggregate_uses_default_when_measurement_error_is_missing() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[4],
            method_id=["TRGB"],
            modulus=[29.0],
            em_modulus=[np.nan],
            ep_modulus=[np.nan],
            datatype=["regular"],
        )
    )
    default_d, default_e = _expected(29.0, float(DEFAULT_E_MODULUS.to_value(_MAG)))
    assert _mpc(aggregated["d"][0]) == pytest.approx(default_d)
    assert _mpc(aggregated["e_d"][0]) == pytest.approx(default_e)


def test_aggregate_ignores_cf4pp_method_rows() -> None:
    aggregated = aggregate_direct_distances(
        _records(
            pgc=[5],
            method_id=["CF4++"],
            modulus=[30.0],
            em_modulus=[0.2],
            ep_modulus=[0.2],
            datatype=["regular"],
        )
    )
    assert len(aggregated) == 0


def test_select_preferred_prefers_trgb_over_other_methods() -> None:
    preferred = select_preferred_distances(
        table.QTable(
            {
                "pgc": np.asarray([1, 1, 2, 2], dtype=np.int64),
                "method": np.asarray([CF4PP_METHOD, TRGB_METHOD, "TF", CF4PP_METHOD], dtype=str),
                "d": u.Quantity([12.0, 10.0, 8.0, 9.0], _MPC),
                "e_d": u.Quantity([1.5, 0.4, 0.5, 1.0], _MPC),
            }
        )
    )
    by_pgc = {int(row["pgc"]): row for row in preferred}
    assert set(by_pgc) == {1, 2}
    assert str(by_pgc[1]["method"]) == TRGB_METHOD
    assert _mpc(by_pgc[1]["d"]) == pytest.approx(10.0)
    assert str(by_pgc[2]["method"]) == "TF"
    assert _mpc(by_pgc[2]["d"]) == pytest.approx(8.0)
