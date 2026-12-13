import pytest

from app.lib.crossmatch.selection import select_inputs
from app.specs import adminapi as spec


def _row(
    rid: str,
    ra: float,
    dec: float,
    *,
    pgcs: list[int] | None = None,
    design: str | None = None,
    same_name_pgcs: list[int] | None = None,
    claimed_pgc: int | None = None,
) -> dict:
    neighbors = pgcs or []
    return {
        "id": rid,
        "claimed_pgc": claimed_pgc,
        "ra": ra,
        "dec": dec,
        "design": design,
        "cz": None,
        "type_name": None,
        "same_name_pgcs": same_name_pgcs,
        "neighbor_pgcs": neighbors or None,
        "neighbor_ras": [ra] * len(neighbors),
        "neighbor_decs": [dec] * len(neighbors),
        "neighbor_designs": [design] * len(neighbors),
        "neighbor_types": [None] * len(neighbors),
        "neighbor_czs": [None] * len(neighbors),
    }


def test_select_crossmatch_params_require_channel() -> None:
    with pytest.raises(Exception):
        spec.SelectCrossmatchParams.model_validate({"table_name": "raw"})
    with pytest.raises(Exception):
        spec.SelectCrossmatchParams.model_validate({"table_name": "raw", "use_coordinates": True, "radius_arcsec": 0})
    params = spec.SelectCrossmatchParams.model_validate({"table_name": "raw", "use_names": True, "radius_arcsec": 0})
    assert params.use_names is True


def test_select_inputs_unions_channels() -> None:
    inputs = [
        _row("a", 10.0, 20.0, pgcs=[100], design="NGC 1", same_name_pgcs=[200], claimed_pgc=300),
        _row("b", 180.0, 0.0),
    ]
    selected = {
        item.record_id: item
        for item in select_inputs(
            inputs,
            use_coordinates=True,
            use_names=True,
            pgc_column="pgc",
            radius_deg=30 / 3600,
            layer2_pgcs=lambda pgcs: set(pgcs),
        )
    }
    assert selected["a"].candidates == [100, 200, 300]
    assert selected["b"].candidates == []


def test_select_inputs_respects_channel_flags() -> None:
    inputs = [_row("a", 10.0, 20.0, pgcs=[100], same_name_pgcs=[200], claimed_pgc=300)]
    coords_only = select_inputs(
        inputs,
        use_coordinates=True,
        use_names=False,
        pgc_column=None,
        radius_deg=30 / 3600,
        layer2_pgcs=lambda _: set(),
    )[0]
    names_only = select_inputs(
        inputs,
        use_coordinates=False,
        use_names=True,
        pgc_column=None,
        radius_deg=30 / 3600,
        layer2_pgcs=lambda _: set(),
    )[0]
    pgc_only = select_inputs(
        inputs,
        use_coordinates=False,
        use_names=False,
        pgc_column="pgc",
        radius_deg=30 / 3600,
        layer2_pgcs=lambda pgcs: set(pgcs),
    )[0]
    unknown_pgc = select_inputs(
        inputs,
        use_coordinates=False,
        use_names=False,
        pgc_column="pgc",
        radius_deg=30 / 3600,
        layer2_pgcs=lambda _: set(),
    )[0]
    assert coords_only.candidates == [100]
    assert names_only.candidates == [200]
    assert pgc_only.candidates == [300]
    assert unknown_pgc.candidates == []
