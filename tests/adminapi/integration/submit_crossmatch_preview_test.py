import pytest
import structlog
from psycopg import sql

from app.adminapi import model, repository
from app.adminapi.domain.crossmatch import CrossmatchManager
from app.lib.crossmatch.data import write_crossmatch_rows
from app.lib.crossmatch.models import Parameter
from app.lib.crossmatch.selection import write_candidate_rows
from app.lib.storage import enums, postgres
from app.lib.web import errors
from app.specs import adminapi
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


def _create_table(repo: repository.Repository, table_name: str) -> None:
    bib_id = repo.create_bibliography(table_name, 2000, ["test"], "test")
    repo.create_table(
        model.Layer0TableMeta(
            postgres.TableInfo(schema=repository.RAWDATA_SCHEMA, name=table_name),
            bib_id,
        )
    )


def test_preview_submit_crossmatch_filters(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_preview_filters"
    new_id = 1
    name_false_id = 2
    matched_id = 3
    name_null_id = 4
    _create_table(repo, table_name)
    with repo.with_tx():
        repo.register_records(table_name, [new_id, name_false_id, matched_id, name_null_id])
    repo.register_pgcs([11, 12, 13])
    with repo.with_tx():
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
    manager = CrossmatchManager(repo)

    unfiltered = manager.preview_submit(adminapi.PreviewSubmitCrossmatchRequest(table_name=table_name, sample_size=20))
    assert {row.record_id for row in unfiltered.rows} == {new_id, name_false_id, matched_id, name_null_id}
    assert unfiltered.eligible_percent == 100.0

    existing_only = manager.preview_submit(
        adminapi.PreviewSubmitCrossmatchRequest(
            table_name=table_name, sample_size=20, include_new=False, require_parameters=[]
        )
    )
    assert {row.record_id for row in existing_only.rows} == {name_false_id, matched_id, name_null_id}

    required = manager.preview_submit(
        adminapi.PreviewSubmitCrossmatchRequest(
            table_name=table_name,
            sample_size=20,
            require_parameters=["coordinates", "name"],
        )
    )
    assert {row.record_id for row in required.rows} == {new_id, matched_id}
    assert (required.new_count, required.existing_count) == (1, 1)

    new_only = manager.preview_submit(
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
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_preview_filter"
    kept_id = 1
    dropped_id = 2
    _create_table(repo, table_name)
    table = sql.Identifier("rawdata", table_name)
    storage.exec(sql.SQL("ALTER TABLE {} ADD COLUMN __record_id bigint").format(table))
    storage.exec(sql.SQL("ALTER TABLE {} ADD COLUMN survey text").format(table))
    storage.exec(
        sql.SQL("INSERT INTO {} (__record_id, survey) VALUES (%s, %s), (%s, %s)").format(table),
        params=[kept_id, "SDSS", dropped_id, "other"],
    )
    with repo.with_tx():
        repo.register_records(table_name, [kept_id, dropped_id])
    with repo.with_tx():
        write_crossmatch_rows(
            storage,
            [
                (kept_id, enums.RecordTriageStatus.RESOLVED, []),
                (dropped_id, enums.RecordTriageStatus.RESOLVED, []),
            ],
        )

    response = CrossmatchManager(repo).preview_submit(
        adminapi.PreviewSubmitCrossmatchRequest(table_name=table_name, sample_size=20, row_filter="survey = 'SDSS'")
    )
    assert {row.record_id for row in response.rows} == {kept_id}
    assert response.sample_count == 1
    assert response.eligible_percent == 100.0


def test_preview_submit_crossmatch_missing_table(pg_storage: PostgresTestStorage) -> None:
    repo = repository.Repository(pg_storage.get_storage(), structlog.get_logger())
    with pytest.raises(errors.NotFoundError):
        CrossmatchManager(repo).preview_submit(adminapi.PreviewSubmitCrossmatchRequest(table_name="missing"))


def test_preview_submit_crossmatch_v2(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_preview_v2"
    _create_table(repo, table_name)
    with repo.with_tx():
        repo.register_records(table_name, [1, 2, 3])
    repo.register_pgcs([100])
    storage.exec(
        "INSERT INTO icrs.data (record_id, ra, dec, e_ra, e_dec) VALUES "
        "(1, 10.0, 20.0, 0.1, 0.1), (2, 180.0, 0.0, 0.1, 0.1)"
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, ra, e_ra, dec, e_dec) VALUES (100, 'NGC 100', 10.0, 0.1, 20.0, 0.1)"
    )
    with repo.with_tx():
        write_candidate_rows(storage, [(1, [100]), (2, [100]), (3, [])])

    response = CrossmatchManager(repo).preview_submit_v2(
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
    assert by_id[1].outcome == "existing"
    assert by_id[1].pgc == 100
    assert by_id[1].rules == {"within_radius": True}
    assert by_id[2].outcome == "new"
    assert by_id[2].rules == {"within_radius": False}
    assert by_id[3].outcome == "new"


def test_preview_submit_crossmatch_v2_pvalue(pg_storage: PostgresTestStorage) -> None:
    storage = pg_storage.get_storage()
    repo = repository.Repository(storage, structlog.get_logger())
    table_name = "submit_preview_v2_pvalue"
    _create_table(repo, table_name)
    with repo.with_tx():
        repo.register_records(table_name, [1, 2])
    repo.register_pgcs([100])
    storage.exec(
        "INSERT INTO icrs.data (record_id, ra, dec, e_ra, e_dec) VALUES "
        "(1, 10.0, 20.0, 0.001, 0.001), (2, 180.0, 0.0, 0.001, 0.001)"
    )
    storage.exec(
        "INSERT INTO layer2.objects (pgc, name, objtype, ra, e_ra, dec, e_dec) "
        "VALUES (100, 'NGC 100', 'G', 10.0, 0.001, 20.0, 0.001)"
    )
    with repo.with_tx():
        write_candidate_rows(storage, [(1, [100]), (2, [100])])

    response = CrossmatchManager(repo).preview_submit_v2(
        adminapi.PreviewSubmitCrossmatchV2Request(
            table_name=table_name,
            sample_size=20,
            accept_mode="exactly_one",
            rules={"pvalue": {"min_p": 0.05}},
        )
    )
    by_id = {row.record_id: row for row in response.rows}
    assert by_id[1].outcome == "existing"
    assert by_id[1].rules == {"pvalue": True}
    assert 2 not in by_id
