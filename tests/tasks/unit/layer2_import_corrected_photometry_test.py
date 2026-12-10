from astropy import table
from astropy import units as u

from app.tasks import layer2_import_corrected_photometry


def _row(
    *,
    mag: float = 15.0,
    ebv: float | None = 0.1,
    a_ebv: float | None = 3.303,
    t: float | None = 5.0,
    a25: float | None = 20.0,
    b25: float | None = 10.0,
    e_mag: float = 0.05,
    band: str = "g",
) -> table.QTable:
    mag_unit = u.Unit("mag")
    arcsec = u.Unit("arcsec")
    return table.QTable(
        {
            "pgc": [1],
            "band": [band],
            "mag": u.Quantity([mag], mag_unit),
            "e_mag": u.Quantity([e_mag], mag_unit),
            "ebv": u.Quantity([ebv if ebv is not None else float("nan")], mag_unit),
            "t": u.Quantity([t if t is not None else float("nan")], u.dimensionless_unscaled),
            "a25": u.Quantity([a25 if a25 is not None else float("nan")], arcsec),
            "b25": u.Quantity([b25 if b25 is not None else float("nan")], arcsec),
            "a_ebv": u.Quantity(
                [a_ebv if a_ebv is not None else float("nan")],
                u.dimensionless_unscaled,
            ),
        }
    )


def test_correct_photometry_empty() -> None:
    corrected = layer2_import_corrected_photometry.correct_photometry(table.QTable())
    assert len(corrected) == 0


def test_correct_photometry_packs_finite_rows() -> None:
    corrected = layer2_import_corrected_photometry.correct_photometry(_row())
    assert len(corrected) == 1
    assert int(corrected["pgc"][0]) == 1
    assert str(corrected["band"][0]) == "g"
    assert u.Quantity(corrected["mag"][0]).unit.is_equivalent(u.Unit("mag"))


def test_correct_photometry_skips_non_finite_physics_inputs() -> None:
    mag_unit = u.Unit("mag")
    arcsec = u.Unit("arcsec")
    rows = table.QTable(
        {
            "pgc": [1, 1],
            "band": ["B", "g"],
            "mag": u.Quantity([16.0, 12.0], mag_unit),
            "e_mag": u.Quantity([0.05, 0.05], mag_unit),
            "ebv": u.Quantity([0.1, 0.2], mag_unit),
            "t": u.Quantity([5.0, float("nan")], u.dimensionless_unscaled),
            "a25": u.Quantity([20.0, float("nan")], arcsec),
            "b25": u.Quantity([10.0, float("nan")], arcsec),
            "a_ebv": u.Quantity([float("nan"), 3.303], u.dimensionless_unscaled),
        }
    )
    corrected = layer2_import_corrected_photometry.correct_photometry(rows)
    assert len(corrected) == 0


def test_correct_photometry_skips_bad_e_mag() -> None:
    corrected = layer2_import_corrected_photometry.correct_photometry(_row(e_mag=25.0))
    assert len(corrected) == 0


def test_correct_photometry_skips_out_of_range_corrected_mag() -> None:
    # After subtracting large galactic extinction the corrected mag falls below -5.
    corrected = layer2_import_corrected_photometry.correct_photometry(
        _row(mag=22.770195, ebv=15.513574, a_ebv=4.239, t=5.0, a25=20.0, b25=10.0)
    )
    assert len(corrected) == 0
