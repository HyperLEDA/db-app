import dataclasses
from collections.abc import Sequence
from typing import Any, LiteralString, override
from uuid import UUID

import pytest
import structlog
from psycopg import rows as pg_rows
from psycopg import sql

from app import tasks
from app.lib.crossmatch import selection as crossmatch_selection
from app.tasks.select_crossmatch.task import SelectCrossmatchTask
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _run_select_crossmatch(
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
    table_name: str,
    *,
    radius_arcsec: float = 30.0,
    use_coordinates: bool = True,
    use_names: bool = False,
    pgc_column: str = "",
    row_filter: str = "",
    batch_size: int = 10,
) -> list[list[dict[str, object]]]:
    tables: list[list[dict[str, object]]] = []

    def create_table(**kwargs: Any) -> UUID:
        tables.append(kwargs["table"])
        return UUID(int=2)

    monkeypatch.setattr("prefect.artifacts.create_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.update_progress_artifact", lambda **_: UUID(int=1))
    monkeypatch.setattr("prefect.artifacts.create_table_artifact", create_table)
    task = SelectCrossmatchTask(
        structlog.get_logger(),
        {
            "table_name": table_name,
            "use_coordinates": use_coordinates,
            "use_names": use_names,
            "pgc_column": pgc_column,
            "row_filter": row_filter,
            "radius_arcsec": radius_arcsec,
            "batch_size": batch_size,
        },
    )
    task.prepare(tasks.Config(storage=pg_storage.config))
    try:
        task.run()
    finally:
        task.cleanup()
    return tables


def test_select_crossmatch_writes_candidates(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    table_name = "xmatch_v2_write"
    layer_seed.seed_crossmatch_preview_table(pg_storage.storage, table_name)
    tables = _run_select_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=30.0)
    stored = pg_storage.storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert tables[-1][0]["count"] + tables[-1][1]["count"] == 2
    assert stored == [
        {"record_id": 1, "pgc": 100},
        {"record_id": 2, "pgc": None},
    ]


def test_select_crossmatch_rerun_replaces_rows(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_replace"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    _run_select_crossmatch(pg_storage, monkeypatch, table_name, radius_arcsec=30.0)
    first = storage.query("SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST")
    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=False,
        use_names=True,
        radius_arcsec=30.0,
    )
    second = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert first == [
        {"record_id": 1, "pgc": 100},
        {"record_id": 2, "pgc": None},
    ]
    assert second == [
        {"record_id": 1, "pgc": None},
        {"record_id": 2, "pgc": None},
    ]


def test_select_crossmatch_names_channel(pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_names"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s)",
        params=[2, "NGC 1"],
    )
    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=False,
        use_names=True,
        radius_arcsec=1.0,
    )
    stored = {
        row["record_id"]: row["pgc"]
        for row in storage.query("SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id")
    }
    assert stored == {1: None, 2: 100}


def test_select_crossmatch_unions_all_designations_across_batches(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_v2_multi_names"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s), (%s, %s), (%s, %s)",
        params=[2, "A_UNMATCHED", 2, "NGC 1", 2, "Z_UNMATCHED"],
    )
    tables = _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=True,
        use_names=True,
        radius_arcsec=30.0,
        batch_size=1,
    )
    stored = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert len(tables) == 2
    assert tables[-1] == [
        {"bucket": "with_candidates", "count": 2, "percent": 100.0},
        {"bucket": "without_candidates", "count": 0, "percent": 0.0},
    ]
    assert stored == [
        {"record_id": 1, "pgc": 100},
        {"record_id": 2, "pgc": 100},
    ]


def test_select_crossmatch_zones_and_hash_channels_match_small_paths(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    bib_id = layer_seed.create_bibliography(storage, "bib-bulk-parity", 2020, ["test"], "test")
    ref_table = "xmatch_ref_submitted"
    layer_seed.create_table(storage, ref_table, bib_id)
    layer_seed.register_records(storage, ref_table, [10])
    layer_seed.register_pgcs(storage, [100, 101, 102, 103])
    layer_seed.upsert_pgc(storage, {10: 103})
    storage.exec(
        "INSERT INTO designation.data (record_id, design) VALUES (%s, %s)",
        params=[10, "ALIAS_103"],
    )
    storage.exec(
        """
        INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES
            (100, 'WRAP_ZERO', 0.001, 0.0),
            (101, 'NORTH_POLE', 180.0, 89.995),
            (102, 'CLAIMED_ONLY', 200.0, -30.0),
            (103, 'SUBMITTED_ALIAS_TARGET', 250.0, 15.0)
        """
    )

    table_name = "xmatch_v2_bulk_parity"
    table_id = layer_seed.create_table(storage, table_name, bib_id)
    storage.exec(
        f'ALTER TABLE rawdata."{table_name}" '
        "ADD COLUMN __record_id bigint, ADD COLUMN claimed_pgc bigint, ADD COLUMN keep boolean"
    )
    record_ids = [21, 22, 23, 24, 25]
    layer_seed.register_records(storage, table_name, record_ids)
    storage.exec(
        f"""
        INSERT INTO rawdata."{table_name}" (__record_id, claimed_pgc, keep) VALUES
            (21, NULL, true),
            (22, NULL, true),
            (23, 102, true),
            (24, 999999, true),
            (25, 102, false)
        """
    )
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        [21, 22, 23, 24, 25],
        [
            [359.999, 0.1, 0.0, 0.1],
            [0.0, 0.1, 89.995, 0.1],
            [50.0, 0.1, -10.0, 0.1],
            [60.0, 0.1, 10.0, 0.1],
            [0.001, 0.1, 0.0, 0.1],
        ],
    )
    storage.exec(
        """
        INSERT INTO designation.data (record_id, design) VALUES
            (23, 'ALIAS_103'),
            (24, 'SELF_UNSUBMITTED')
        """
    )

    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=True,
        use_names=True,
        pgc_column="claimed_pgc",
        row_filter="keep",
        radius_arcsec=45.0,
    )
    small_rows = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )

    # Force table-range scope + Zones hash join + Names hash join on the exact same dataset.
    monkeypatch.setattr(crossmatch_selection, "COORDINATES_ZONES_THRESHOLD", 0)
    monkeypatch.setattr(crossmatch_selection, "NAMES_HASH_THRESHOLD", 0)
    monkeypatch.setattr(crossmatch_selection, "ID_SCOPE_THRESHOLD", 0)
    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=True,
        use_names=True,
        pgc_column="claimed_pgc",
        row_filter="keep",
        radius_arcsec=45.0,
    )
    bulk_rows = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )

    expected = [
        {"record_id": 21, "pgc": 100},
        {"record_id": 22, "pgc": 101},
        {"record_id": 23, "pgc": 102},
        {"record_id": 23, "pgc": 103},
        {"record_id": 24, "pgc": None},
    ]
    assert small_rows == expected
    assert bulk_rows == expected

    preview = crossmatch_selection.preview_selection(
        storage,
        table_id,
        table_name,
        [21, 22, 23, 24],
        crossmatch_selection.build_channels(
            use_coordinates=True,
            radius_deg=45.0 / 3600.0,
            use_names=True,
            pgc_column="claimed_pgc",
        ),
        row_limit=2,
    )
    assert preview.sample_count == 4
    assert preview.candidate_counts == {0: 1, 1: 2, 2: 1}
    assert len(preview.rows) == 2


def test_candidate_deletes_use_partial_indexes(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.storage
    bib_id = layer_seed.create_bibliography(storage, "bib-idx-plan", 2020, ["test"], "test")
    table_name = "xmatch_idx_plan"
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [1, 2])
    layer_seed.register_pgcs(storage, [100])
    crossmatch_selection.write_candidate_rows(storage, [(1, [100]), (2, [])])

    with (
        storage.get_pool().connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=pg_rows.tuple_row) as cur,
    ):
        cur.execute("SET LOCAL enable_seqscan = off")
        plan_non_null = " ".join(
            str(row[0])
            for row in cur.execute(
                "EXPLAIN DELETE FROM layer0.crossmatch_candidates WHERE record_id BETWEEN 1 AND 2 AND pgc IS NOT NULL"
            ).fetchall()
        )
        plan_null = " ".join(
            str(row[0])
            for row in cur.execute(
                "EXPLAIN DELETE FROM layer0.crossmatch_candidates WHERE record_id BETWEEN 1 AND 2 AND pgc IS NULL"
            ).fetchall()
        )
    assert "crossmatch_candidates_record_pgc_uidx" in plan_non_null
    assert "crossmatch_candidates_record_null_uidx" in plan_null


@dataclasses.dataclass(frozen=True)
class _StaticPgcChannel(crossmatch_selection.SearchChannel):
    target_record_id: int
    pgc: int

    @property
    @override
    def name(self) -> str:
        return "static_pgc"

    @override
    def session_settings(self, scope: crossmatch_selection.SelectionScope) -> Sequence[LiteralString]:
        _ = scope
        return ()

    @override
    def build_query(self, scope: crossmatch_selection.SelectionScope) -> tuple[sql.Composed, dict[str, object]]:
        _ = scope
        return (
            sql.SQL("SELECT %(rid)s::bigint AS record_id, %(pgc)s::integer AS pgc"),
            {"rid": self.target_record_id, "pgc": self.pgc},
        )


def test_custom_search_channel_composes_with_builtin_channels(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.storage
    table_name = "xmatch_custom_channel"
    layer_seed.seed_crossmatch_preview_table(storage, table_name)
    layer_seed.register_pgcs(storage, [999])
    storage.exec("INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (999, 'CUSTOM', 50.0, 50.0)")
    table_id = int(storage.query_one("SELECT id FROM layer0.tables WHERE table_name = %s", params=[table_name])["id"])

    channels: list[crossmatch_selection.SearchChannel] = [
        *crossmatch_selection.build_channels(
            use_coordinates=True,
            radius_deg=30.0 / 3600.0,
            use_names=False,
            pgc_column=None,
        ),
        _StaticPgcChannel(target_record_id=2, pgc=999),
    ]
    preview = crossmatch_selection.preview_selection(storage, table_id, table_name, [1, 2], channels, row_limit=10)
    by_id = {row.record_id: [c.pgc for c in row.candidates] for row in preview.rows}
    assert by_id == {1: [100], 2: [999]}


def test_sparse_table_range_scope_and_parallel_hash_disabled(
    pg_storage: PostgresTestStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = pg_storage.storage
    bib_id = layer_seed.create_bibliography(storage, "bib-sparse", 2020, ["test"], "test")
    table_name = "xmatch_sparse_range"
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [1, 1000])
    layer_seed.register_pgcs(storage, [100])
    layer_seed.save_structured_data(
        storage,
        "icrs.data",
        ["ra", "e_ra", "dec", "e_dec"],
        [1, 1000],
        [[10.0, 0.1, 20.0, 0.1], [180.0, 0.1, 0.0, 0.1]],
    )
    storage.exec("INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (100, 'NGC 1', 10.0, 20.0)")
    storage.exec("INSERT INTO designation.data (record_id, design) VALUES (1000, 'NGC 1')")

    monkeypatch.setattr(crossmatch_selection, "COORDINATES_ZONES_THRESHOLD", 0)
    monkeypatch.setattr(crossmatch_selection, "NAMES_HASH_THRESHOLD", 0)
    monkeypatch.setattr(crossmatch_selection, "ID_SCOPE_THRESHOLD", 0)

    _run_select_crossmatch(
        pg_storage,
        monkeypatch,
        table_name,
        use_coordinates=True,
        use_names=True,
        radius_arcsec=30.0,
    )
    stored = storage.query(
        "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id, pgc NULLS FIRST"
    )
    assert stored == [{"record_id": 1, "pgc": 100}, {"record_id": 1000, "pgc": 100}]
