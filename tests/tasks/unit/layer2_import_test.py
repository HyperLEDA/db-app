import datetime
from unittest import mock

import numpy as np
import pytest
import structlog
from astropy import table
from astropy import units as u

from app.lib.physics import velocity as phys
from app.tasks import (
    interface,
    layer2_common,
    layer2_import,
    layer2_import_geometry,
    layer2_import_morphology,
    layer2_import_photometry,
    layer2_import_redshift,
)


def _redshift_table(pgc: list[int], cz: list[float], e_cz: list[float], datatype: list[str]) -> table.QTable:
    kms = u.Unit("km/s")
    return table.QTable({"pgc": pgc, "cz": cz * kms, "e_cz": e_cz * kms, "datatype": datatype})


def _morphology_table(
    pgc: list[int],
    t: list[float],
    em: list[float | None],
    ep: list[float | None],
    datatype: list[str],
) -> table.QTable:
    return table.QTable({"pgc": pgc, "t": t, "em": em, "ep": ep, "datatype": datatype})


@pytest.mark.parametrize(
    ("rows", "expected_cz"),
    [
        (_redshift_table([1, 1], [1000.0, 2000.0], [10.0, 20.0], ["regular", "regular"]), 1200.0),
        (
            _redshift_table(
                [1, 1, 1], [1000.0, 2000.0, 5000.0], [10.0, 20.0, 1.0], ["regular", "preliminary", "compilation"]
            ),
            1200.0,
        ),
        (_redshift_table([1, 1], [1000.0, 2000.0], [10.0, 20.0], ["compilation", "compilation"]), 1200.0),
    ],
)
def test_aggregate_redshift(rows: table.QTable, expected_cz: float) -> None:
    agg = layer2_import_redshift.aggregate_redshift(rows)
    assert len(agg) == 1
    assert float(agg["cz"][0].to_value(u.Unit("km/s"))) == pytest.approx(expected_cz)


def test_weighted_mean_cz_error() -> None:
    agg = layer2_import_redshift.aggregate_redshift(
        _redshift_table([1, 1], [1000.0, 2000.0], [10.0, 20.0], ["regular", "regular"])
    )
    formal_err = (1.0 / 10.0**2 + 1.0 / 20.0**2) ** (-0.5)
    assert float(agg["e_cz"][0].to_value(u.Unit("km/s"))) == pytest.approx(formal_err)


def test_redshift_per_pgc_compilation_filtering() -> None:
    agg = layer2_import_redshift.aggregate_redshift(
        _redshift_table(
            [1, 1, 2, 2],
            [1000.0, 5000.0, 1000.0, 2000.0],
            [10.0, 1.0, 10.0, 20.0],
            ["regular", "compilation", "compilation", "compilation"],
        )
    )
    by_pgc = {int(pgc): i for i, pgc in enumerate(agg["pgc"])}
    assert float(agg["cz"][by_pgc[1]].to_value(u.Unit("km/s"))) == pytest.approx(1000.0)
    assert float(agg["cz"][by_pgc[2]].to_value(u.Unit("km/s"))) == pytest.approx(1200.0)


@pytest.mark.parametrize(
    ("rows", "expected_t"),
    [
        (_morphology_table([1, 1], [1.0, 3.0], [0.2, 0.4], [0.6, 0.8], ["regular", "regular"]), 2.0),
        (
            _morphology_table(
                [1, 1, 1], [1.0, 3.0, 9.0], [0.2, 0.4, 0.1], [0.2, 0.4, 0.1], ["regular", "preliminary", "compilation"]
            ),
            2.0,
        ),
        (_morphology_table([1, 1], [1.0, 3.0], [0.2, 0.4], [0.2, 0.4], ["compilation", "compilation"]), 2.0),
    ],
)
def test_aggregate_morphology(rows: table.QTable, expected_t: float) -> None:
    agg = layer2_import_morphology.aggregate_morphology(rows)
    assert len(agg) == 1
    assert float(agg["t"][0]) == pytest.approx(expected_t)


def test_mean_morphology_errors() -> None:
    agg = layer2_import_morphology.aggregate_morphology(
        _morphology_table([1, 1], [1.0, 3.0], [0.2, 0.4], [0.6, 0.8], ["regular", "regular"])
    )
    assert float(agg["em"][0]) == pytest.approx(0.3)
    assert float(agg["ep"][0]) == pytest.approx(0.7)


def _photometry_table(
    pgc: list[int],
    band: list[str],
    mag: list[float],
    e_mag: list[float | None],
    datatype: list[str],
) -> table.QTable:
    return table.QTable({"pgc": pgc, "band": band, "mag": mag, "e_mag": e_mag, "datatype": datatype})


def test_aggregate_photometry_inverse_variance() -> None:
    agg = layer2_import_photometry.aggregate_photometry(
        _photometry_table([1, 1], ["V", "V"], [12.0, 13.0], [0.1, 0.2], ["regular", "regular"])
    )
    assert len(agg) == 1
    assert float(agg["mag"][0]) == pytest.approx(12.2)
    assert float(agg["e_mag"][0]) == pytest.approx((1.0 / 0.1**2 + 1.0 / 0.2**2) ** -0.5)


def test_aggregate_photometry_excludes_compilation_per_band() -> None:
    agg = layer2_import_photometry.aggregate_photometry(
        _photometry_table(
            [1, 1, 1],
            ["V", "V", "B"],
            [10.0, 20.0, 15.0],
            [0.1, 0.1, 0.1],
            ["regular", "compilation", "compilation"],
        )
    )
    by_band = {str(band): i for i, band in enumerate(agg["band"])}
    assert float(agg["mag"][by_band["V"]]) == pytest.approx(10.0)
    assert float(agg["mag"][by_band["B"]]) == pytest.approx(15.0)


def test_aggregate_photometry_defaults_null_error() -> None:
    agg = layer2_import_photometry.aggregate_photometry(_photometry_table([1], ["V"], [12.0], [None], ["regular"]))
    assert float(agg["mag"][0]) == pytest.approx(12.0)
    assert float(agg["e_mag"][0]) == pytest.approx(layer2_import_photometry.DEFAULT_E_MAG)


def test_morphology_per_pgc_compilation_filtering() -> None:
    agg = layer2_import_morphology.aggregate_morphology(
        _morphology_table(
            [1, 1, 2, 2],
            [1.0, 9.0, 1.0, 3.0],
            [0.2, 0.1, 0.2, 0.4],
            [0.2, 0.1, 0.2, 0.4],
            ["regular", "compilation", "compilation", "compilation"],
        )
    )
    by_pgc = {int(pgc): i for i, pgc in enumerate(agg["pgc"])}
    assert float(agg["t"][by_pgc[1]]) == pytest.approx(1.0)
    assert float(agg["t"][by_pgc[2]]) == pytest.approx(2.0)


def _geometry_table(
    pgc: list[int],
    a: list[float],
    b: list[float],
    pa: list[float],
    band: list[str],
    waveref: list[float],
    datatype: list[str],
    kind: list[str],
    e_a: list[float] | None = None,
    e_b: list[float] | None = None,
    e_pa: list[float] | None = None,
) -> table.QTable:
    n = len(pgc)
    return table.QTable(
        {
            "pgc": pgc,
            "a": u.Quantity(a, u.Unit("arcsec")),
            "e_a": u.Quantity(e_a if e_a is not None else [np.nan] * n, u.Unit("arcsec")),
            "b": u.Quantity(b, u.Unit("arcsec")),
            "e_b": u.Quantity(e_b if e_b is not None else [np.nan] * n, u.Unit("arcsec")),
            "pa": u.Quantity(pa, u.Unit("deg")),
            "e_pa": u.Quantity(e_pa if e_pa is not None else [np.nan] * n, u.Unit("deg")),
            "band": band,
            "waveref": waveref,
            "datatype": datatype,
            "kind": kind,
        }
    )


@pytest.mark.parametrize(
    ("_name", "rows", "expected"),
    [
        (
            "half-light mean",
            _geometry_table(
                [1, 1],
                [10.0, 30.0],
                [5.0, 15.0],
                [10.0, 30.0],
                ["r_DECam", "g_DECam"],
                [6400.0, 4800.0],
                ["regular", "regular"],
                ["re", "re"],
            ),
            {"a25": None, "b25": None, "pa25": None, "a_re": 20.0, "b_re": 10.0, "pa_re": 20.0},
        ),
        (
            "d25 prefers B",
            _geometry_table(
                [1, 1, 1],
                [10.0, 20.0, 40.0],
                [8.0, 10.0, 20.0],
                [80.0, 100.0, 90.0],
                ["B", "r_DECam", "g_DECam"],
                [4400.0, 6400.0, 4800.0],
                ["regular", "regular", "regular"],
                ["d25", "d25", "d25"],
            ),
            {"a25": 10.0, "b25": 8.0, "pa25": 80.0, "a_re": None, "b_re": None, "pa_re": None},
        ),
        (
            "d25 averages all bands when B is missing",
            _geometry_table(
                [1, 1],
                [20.0, 30.0],
                [10.0, 12.0],
                [20.0, 40.0],
                ["r_DECam", "g_DECam"],
                [6400.0, 4800.0],
                ["regular", "regular"],
                ["d25", "d25"],
            ),
            {"a25": 25.0, "b25": 11.0, "pa25": 30.0, "a_re": None, "b_re": None, "pa_re": None},
        ),
        (
            "compilation dropped per ellipse set",
            _geometry_table(
                [1, 1, 1],
                [10.0, 100.0, 6.0],
                [5.0, 50.0, 3.0],
                [20.0, 40.0, 10.0],
                ["B", "B", "r_DECam"],
                [4400.0, 4400.0, 6400.0],
                ["regular", "compilation", "compilation"],
                ["d25", "d25", "re"],
            ),
            {"a25": 10.0, "b25": 5.0, "pa25": 20.0, "a_re": 6.0, "b_re": 3.0, "pa_re": 10.0},
        ),
        (
            "PA wraps at 180",
            _geometry_table(
                [1, 1],
                [10.0, 12.0],
                [5.0, 6.0],
                [10.0, 170.0],
                ["B", "B"],
                [4400.0, 4400.0],
                ["regular", "regular"],
                ["d25", "d25"],
            ),
            {"a25": 11.0, "b25": 5.5, "pa25": 0.0, "a_re": None, "b_re": None, "pa_re": None},
        ),
        (
            "non-optical bands dropped",
            _geometry_table(
                [1, 1],
                [10.0, 80.0],
                [5.0, 40.0],
                [20.0, 30.0],
                ["B", "W1"],
                [4400.0, 33526.0],
                ["regular", "regular"],
                ["d25", "d25"],
            ),
            {"a25": 10.0, "b25": 5.0, "pa25": 20.0, "a_re": None, "b_re": None, "pa_re": None},
        ),
        (
            "inverse-variance weights",
            _geometry_table(
                [1, 1],
                [10.0, 30.0],
                [5.0, 15.0],
                [20.0, 40.0],
                ["B", "B"],
                [4400.0, 4400.0],
                ["regular", "regular"],
                ["d25", "d25"],
                e_a=[1.0, 3.0],
                e_b=[1.0, 3.0],
                e_pa=[1.0, 3.0],
            ),
            {"a25": 12.0, "b25": 6.0, "pa25": 21.882848934324247, "a_re": None, "b_re": None, "pa_re": None},
        ),
        (
            "inverted axes swapped",
            _geometry_table(
                [1, 1],
                [10.0, 4.0],
                [9.0, 3.5],
                [10.0, 10.0],
                ["B", "B"],
                [4400.0, 4400.0],
                ["regular", "regular"],
                ["re", "re"],
                e_a=[10.0, 1.0],
                e_b=[10.0, 10.0],
                e_pa=[10.0, 10.0],
            ),
            {"a25": None, "b25": None, "pa25": None, "a_re": 6.25, "b_re": 4.1 / 1.01, "pa_re": 100.0},
        ),
    ],
)
def test_aggregate_geometry(_name: str, rows: table.QTable, expected: dict[str, float | None]) -> None:
    agg = layer2_import_geometry.aggregate_geometry(rows)
    assert len(agg) == 1
    for column, value in expected.items():
        if value is None:
            assert agg[column][0] is None
        elif column.startswith("pa"):
            assert float(agg[column][0]) == pytest.approx(value, abs=1e-6)
        else:
            assert float(agg[column][0]) == pytest.approx(value)


def test_morphology_null_uncertainties() -> None:
    agg = layer2_import_morphology.aggregate_morphology(
        _morphology_table(
            [1, 1, 2, 2],
            [1.0, 3.0, 4.0, 6.0],
            [0.2, None, None, None],
            [0.4, None, None, None],
            ["regular", "regular", "regular", "regular"],
        )
    )
    by_pgc = {int(pgc): i for i, pgc in enumerate(agg["pgc"])}
    assert float(agg["em"][by_pgc[1]]) == pytest.approx(0.2)
    assert float(agg["ep"][by_pgc[1]]) == pytest.approx(0.4)
    assert agg["em"][by_pgc[2]] is None
    assert agg["ep"][by_pgc[2]] is None


def test_majority_type_name() -> None:
    tbl = table.QTable({"pgc": [1, 1, 1, 2], "type_name": ["G", "G", "*", "QSO"]})
    pgcs, type_names = layer2_common.majority_vote_by_pgc(tbl, "type_name")
    by_pgc = {int(pgc): str(type_name) for pgc, type_name in zip(pgcs, type_names, strict=True)}
    assert by_pgc[1] == "G" and by_pgc[2] == "QSO"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (datetime.datetime(2020, 1, 2, 3, 4, 5), datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)),  # noqa: DTZ001
        (
            datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
            datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
        ),
        ("2020-01-02T03:04:05Z", datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)),
    ],
)
def test_parse_since(value: datetime.datetime | str | None, expected: datetime.datetime | None) -> None:
    got = interface.parse_since(value)
    if value is not None and isinstance(value, datetime.datetime) and value.tzinfo is not None:
        assert got is value
    else:
        assert got == expected


def test_run_passes_params_to_catalog_tasks() -> None:
    since = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    task = layer2_import.Layer2ImportTask(
        structlog.get_logger(),
        batch_size=10,
        dry_run=True,
        since=since,
        cleanup_orphans=False,
    )
    task.pg_storage = mock.Mock()
    task.repository = mock.Mock()
    task.fieldapi_client = mock.Mock()
    task_classes = {name: mock.Mock() for name in layer2_import.CATALOG_TASKS}
    children = {name: mock.Mock() for name in layer2_import.CATALOG_TASKS}
    for name, task_cls in task_classes.items():
        task_cls.return_value = children[name]
    with mock.patch.dict(layer2_import.CATALOG_TASKS, task_classes, clear=True):
        task.run()
    for name, task_cls in task_classes.items():
        task_cls.assert_called_once_with(
            logger=task.log,
            batch_size=10,
            dry_run=True,
            since=since,
            cleanup_orphans=False,
        )
        children[name].run.assert_called_once_with()
        assert children[name].fieldapi_client is task.fieldapi_client


def _velocity_inputs() -> tuple[table.QTable, table.QTable]:
    kms = u.Unit("km/s")
    deg = u.Unit("deg")
    agg = table.QTable({"pgc": [1, 2], "cz": [1000.0, 2000.0] * kms, "e_cz": [10.0, 20.0] * kms})
    icrs = table.QTable(
        {"pgc": [2], "ra": [10.0] * deg, "e_ra": [0.0] * deg, "dec": [20.0] * deg, "e_dec": [0.0] * deg}
    )
    return agg, icrs


def _zero_frames(*names: str) -> dict[str, phys.VelocityFrame]:
    deg = u.Unit("deg")
    kms = u.Unit("km/s")
    frame = phys.VelocityFrame(
        lon=0.0 * deg,
        e_lon=0.0 * deg,
        lat=0.0 * deg,
        e_lat=0.0 * deg,
        vel=0.0 * kms,
        e_vel=0.0 * kms,
    )
    return dict.fromkeys(names, frame)


def test_velocity_skips_pgc_without_icrs() -> None:
    agg, icrs = _velocity_inputs()
    rows = layer2_import_redshift.build_velocity_rows(agg, icrs, _zero_frames("heliocentric"))
    assert list(rows["pgc"]) == [2]


def test_velocity_one_row_per_frame() -> None:
    agg, icrs = _velocity_inputs()
    rows = layer2_import_redshift.build_velocity_rows(agg, icrs, _zero_frames("heliocentric", "local_group", "cmb"))
    assert list(rows["apex"]) == ["heliocentric", "local_group", "cmb"]


def test_velocity_heliocentric_matches_cz() -> None:
    agg, icrs = _velocity_inputs()
    rows = layer2_import_redshift.build_velocity_rows(agg, icrs, _zero_frames("heliocentric"))
    assert float(rows["v"][0].to_value(u.Unit("km/s"))) == pytest.approx(2000.0)
    assert float(rows["e_v"][0].to_value(u.Unit("km/s"))) == pytest.approx(20.0)
