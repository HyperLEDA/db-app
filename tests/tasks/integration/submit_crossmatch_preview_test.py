import uuid

import pytest
import structlog
from psycopg import sql

from app.lib.crossmatch.data import write_crossmatch_rows
from app.lib.crossmatch.models import Parameter
from app.lib.crossmatch.selection import write_candidate_rows
from app.lib.storage import enums
from app.lib.web import errors
from app.specs import adminapi
from app.tasks.repository import Repository
from app.tasks.submit_crossmatch.task import SubmitCrossmatchTask
from app.tasks.submit_crossmatch_v2.task import SubmitCrossmatchV2Task
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _task_repo(pg_storage: PostgresTestStorage) -> Repository:
    return Repository(pg_storage.get_storage(), structlog.get_logger())


def test_preview_submit_crossmatch_filters(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = _task_repo(pg_storage)
    table_name = "submit_preview_filters"
    new_id = str(uuid.uuid4())
    name_false_id = str(uuid.uuid4())
    matched_id = str(uuid.uuid4())
    name_null_id = str(uuid.uuid4())
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, [new_id, name_false_id, matched_id, name_null_id])
    layer_seed.register_pgcs(storage, [11, 12, 13])
    write_crossmatch_rows(
        storage,
        [
            (new_id, enums.RecordTriageStatus.RESOLVED, []),
            (
                name_false_id,
                enums.RecordTriageStatus.RESOLVED,
                [(11, {Parameter.COORDINATES: True, Parameter.NAME: False})],
            ),
            (
                matched_id,
                enums.RecordTriageStatus.RESOLVED,
                [(12, {Parameter.COORDINATES: True, Parameter.NAME: True})],
            ),
            (
                name_null_id,
                enums.RecordTriageStatus.RESOLVED,
                [(13, {Parameter.COORDINATES: True})],
            ),
        ],
    )
    task = SubmitCrossmatchTask(structlog.get_logger(), repo=repo)

    unfiltered = task.preview(adminapi.PreviewSubmitCrossmatchRequest(table_name=table_name, sample_size=20))
    assert {row.record_id for row in unfiltered.rows} == {new_id, name_false_id, matched_id, name_null_id}
    assert unfiltered.eligible_percent == 100.0

    existing_only = task.preview(
        adminapi.PreviewSubmitCrossmatchRequest(
            table_name=table_name, sample_size=20, include_new=False, require_parameters=[]
        )
    )
    assert {row.record_id for row in existing_only.rows} == {name_false_id, matched_id, name_null_id}

    required = task.preview(
        adminapi.PreviewSubmitCrossmatchRequest(
            table_name=table_name,
            sample_size=20,
            require_parameters=["coordinates", "name"],
        )
    )
    assert {row.record_id for row in required.rows} == {new_id, matched_id}
    assert (required.new_count, required.existing_count) == (1, 1)

    new_only = task.preview(
        adminapi.PreviewSubmitCrossmatchRequest(
            table_name=table_name,
            sample_size=20,
            include_existing=False,
            require_parameters=["name"],
        )
    )
    assert {row.record_id for row in new_only.rows} == {new_id}


def test_preview_submit_crossmatch_row_filter(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = _task_repo(pg_storage)
    table_name = "submit_preview_filter"
    kept_id = str(uuid.uuid4())
    dropped_id = str(uuid.uuid4())
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    table = sql.Identifier("rawdata", table_name)
    storage.exec(sql.SQL("ALTER TABLE {} ADD COLUMN hyperleda_internal_id text").format(table))
    storage.exec(sql.SQL("ALTER TABLE {} ADD COLUMN survey text").format(table))
    storage.exec(
        sql.SQL("INSERT INTO {} (hyperleda_internal_id, survey) VALUES (%s, %s), (%s, %s)").format(table),
        params=[kept_id, "SDSS", dropped_id, "other"],
    )
    layer_seed.register_records(storage, table_name, [kept_id, dropped_id])
    write_crossmatch_rows(
        storage,
        [
            (kept_id, enums.RecordTriageStatus.RESOLVED, []),
            (dropped_id, enums.RecordTriageStatus.RESOLVED, []),
        ],
    )

    response = SubmitCrossmatchTask(structlog.get_logger(), repo=repo).preview(
        adminapi.PreviewSubmitCrossmatchRequest(table_name=table_name, sample_size=20, row_filter="survey = 'SDSS'")
    )
    assert {row.record_id for row in response.rows} == {kept_id}
    assert response.sample_count == 1
    assert response.eligible_percent == 100.0


def test_preview_submit_crossmatch_missing_table(pg_storage: PostgresTestStorage) -> None:
    repo = _task_repo(pg_storage)
    with pytest.raises(errors.NotFoundError):
        SubmitCrossmatchTask(structlog.get_logger(), repo=repo).preview(
            adminapi.PreviewSubmitCrossmatchRequest(table_name="missing")
        )


def test_preview_submit_crossmatch_v2(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = _task_repo(pg_storage)
    table_name = "submit_preview_v2"
    bib_id = layer_seed.create_bibliography(storage, table_name, 2000, ["test"], "test")
    layer_seed.create_table(storage, table_name, bib_id)
    layer_seed.register_records(storage, table_name, ["near", "far", "zero"])
    layer_seed.register_pgcs(storage, [100])
    storage.exec(
        "INSERT INTO icrs.data (record_id, ra, dec, e_ra, e_dec) VALUES "
        "('near', 10.0, 20.0, 0.1, 0.1), ('far', 180.0, 0.0, 0.1, 0.1)"
    )
    storage.exec("INSERT INTO layer2.objects (pgc, name, ra, dec) VALUES (100, 'NGC 100', 10.0, 20.0)")
    write_candidate_rows(storage, [("near", [100]), ("far", [100]), ("zero", [])])

    response = SubmitCrossmatchV2Task(structlog.get_logger(), repo=repo).preview(
        adminapi.PreviewSubmitCrossmatchV2Request(
            table_name=table_name,
            sample_size=20,
            accept_mode="both",
            rules_mode="and",
            rules={"within_radius": {"radius_arcsec": 60}},
        )
    )
    by_id = {row.record_id: row for row in response.rows}
    assert response.total_count == 3
    assert (response.new_count, response.existing_count) == (2, 1)
    assert by_id["near"].outcome == "existing"
    assert by_id["near"].pgc == 100
    assert by_id["near"].rules == {"within_radius": True}
    assert by_id["far"].outcome == "new"
    assert by_id["far"].rules == {"within_radius": False}
    assert by_id["zero"].outcome == "new"
