import math

import numpy as np
import pytest

from app.lib.crossmatch import selection as crossmatch_selection
from app.specs import adminapi as spec


def test_select_crossmatch_params_require_channel() -> None:
    with pytest.raises(Exception):
        spec.SelectCrossmatchParams.model_validate({"table_name": "raw"})
    with pytest.raises(Exception):
        spec.SelectCrossmatchParams.model_validate({"table_name": "raw", "use_coordinates": True, "radius_arcsec": 0})
    params = spec.SelectCrossmatchParams.model_validate({"table_name": "raw", "use_names": True, "radius_arcsec": 0})
    assert params.use_names is True


def test_build_channels_respects_flags() -> None:
    all_channels = crossmatch_selection.build_channels(
        use_coordinates=True,
        radius_deg=30.0 / 3600.0,
        use_names=True,
        pgc_column="pgc",
    )
    assert [ch.name for ch in all_channels] == ["coordinates", "names", "claimed_pgc"]

    coords_only = crossmatch_selection.build_channels(
        use_coordinates=True,
        radius_deg=30.0 / 3600.0,
        use_names=False,
        pgc_column=None,
    )
    assert [ch.name for ch in coords_only] == ["coordinates"]

    names_only = crossmatch_selection.build_channels(
        use_coordinates=False,
        radius_deg=1.0 / 3600.0,
        use_names=True,
        pgc_column=None,
    )
    assert [ch.name for ch in names_only] == ["names"]

    pgc_only = crossmatch_selection.build_channels(
        use_coordinates=False,
        radius_deg=1.0 / 3600.0,
        use_names=False,
        pgc_column="pgc",
    )
    assert [ch.name for ch in pgc_only] == ["claimed_pgc"]


def test_merge_channel_pairs_unions_and_deduplicates() -> None:
    coords = np.array([(2, 200), (1, 100), (1, 200)], dtype=crossmatch_selection.PAIR_DTYPE)
    names = np.array([(1, 200), (1, 300)], dtype=crossmatch_selection.PAIR_DTYPE)
    claimed = np.array([(1, 100), (3, 400)], dtype=crossmatch_selection.PAIR_DTYPE)

    rids, pgcs = crossmatch_selection.merge_channel_pairs([coords, names, claimed])
    assert list(zip(rids.tolist(), pgcs.tolist(), strict=True)) == [
        (1, 100),
        (1, 200),
        (1, 300),
        (2, 200),
        (3, 400),
    ]


def test_filter_pairs_to_ids() -> None:
    pairs = np.array([(1, 100), (2, 200), (4, 400), (5, 500)], dtype=crossmatch_selection.PAIR_DTYPE)
    eligible = np.array([1, 3, 4], dtype=np.int64)
    filtered = crossmatch_selection.filter_pairs_to_ids(pairs, eligible)
    assert list(zip(filtered["record_id"].tolist(), filtered["pgc"].tolist(), strict=True)) == [
        (1, 100),
        (4, 400),
    ]


def test_spherical_distance_handles_ra_wraparound_and_poles() -> None:
    wrap_dist_arcsec = crossmatch_selection.spherical_distance_deg(359.999, 0.0, 0.001, 0.0) * 3600.0
    assert wrap_dist_arcsec == pytest.approx(7.2, rel=1e-6)

    pole_dist_arcsec = crossmatch_selection.spherical_distance_deg(0.0, 89.995, 180.0, 89.995) * 3600.0
    assert pole_dist_arcsec == pytest.approx(36.0, rel=1e-6)


def test_compute_zone_grid_packs_into_int32_for_all_radii() -> None:
    for radius_arcsec in (0.01, 1.0, 30.0, 60.0, 3600.0):
        zone_height, zmin, cells = crossmatch_selection.compute_zone_grid(radius_arcsec / 3600.0)
        assert zone_height > 0
        assert cells[0] == 1
        assert cells[-1] == 1
        max_zidx = len(cells)
        max_cell = max(cells)
        assert max_zidx < 32768
        assert max_cell < 65536
        assert ((max_zidx << 16) | max_cell) < 2**31
        assert (math.floor(-90.0 / zone_height - 0.5)) - zmin + 1 >= 1
        assert (math.floor(90.0 / zone_height - 0.5) + 1) - zmin + 1 <= len(cells)
