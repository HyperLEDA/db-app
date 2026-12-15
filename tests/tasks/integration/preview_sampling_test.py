import pytest
import structlog
from psycopg import sql

from app.lib.storage import sql_row_filter
from app.specs import adminapi
from app.tasks import repository as tasks_repository
from app.tasks.structured_upload import StructuredCatalogUploadTask
from tests.lib import layer_seed
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")

TABLE_NAME = "preview_table"
ROW_COUNT = 200


@pytest.fixture
def repo(pg_storage: PostgresTestStorage) -> tasks_repository.Repository:
    return tasks_repository.Repository(pg_storage.get_storage(), structlog.get_logger())


@pytest.fixture
def raw_table(pg_storage: PostgresTestStorage) -> str:
    storage = pg_storage.get_storage()
    bib_id = layer_seed.create_bibliography(storage, TABLE_NAME, 2000, ["test"], "test")
    layer_seed.create_table(storage, TABLE_NAME, bib_id)
    table = sql.Identifier("rawdata", TABLE_NAME)
    storage.exec(
        sql.SQL(
            "ALTER TABLE {} ADD COLUMN hyperleda_internal_id text, "
            "ADD COLUMN ra double precision, ADD COLUMN dec double precision, ADD COLUMN type text"
        ).format(table)
    )
    record_ids: list[str] = []
    rows: list[list[object]] = []
    for i in range(ROW_COUNT):
        record_id = f"r{i}"
        record_ids.append(record_id)
        rows.append([record_id, float(i % 360), None if i % 10 == 0 else float(i % 90), "G"])
    with storage.get_pool().connection() as conn:
        with conn.cursor() as cur:
            with cur.copy(sql.SQL("COPY {} (hyperleda_internal_id, ra, dec, type) FROM STDIN").format(table)) as copy:
                for row in rows:
                    copy.write_row(row)
    storage.exec(
        "SELECT meta.setparams(%s, %s, %s, %s::json)",
        params=["rawdata", TABLE_NAME, "ra", '{"unit": "deg"}'],
    )
    storage.exec(
        "SELECT meta.setparams(%s, %s, %s, %s::json)",
        params=["rawdata", TABLE_NAME, "dec", '{"unit": "deg"}'],
    )
    layer_seed.register_records(storage, TABLE_NAME, record_ids)
    return TABLE_NAME


def test_sample_rawdata_small_table(repo: tasks_repository.Repository, raw_table: str) -> None:
    rows = repo.sample_rawdata(raw_table, ["ra", "dec"], 5)

    assert len(rows) == 5
    assert all(set(row) == {"hyperleda_internal_id", "ra", "dec"} for row in rows)
    assert len({row["hyperleda_internal_id"] for row in rows}) == 5


def test_sample_rawdata_tablesample(
    repo: tasks_repository.Repository,
    raw_table: str,
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_storage.get_storage().exec(f'ANALYZE rawdata."{raw_table}"')
    monkeypatch.setattr(tasks_repository.repository, "_TABLESAMPLE_MIN_ROWS_PER_LIMIT", 1)

    rows = repo.sample_rawdata(raw_table, ["ra", "type"], 5)

    assert len(rows) == 5
    assert all(set(row) == {"hyperleda_internal_id", "ra", "type"} for row in rows)


def test_sample_crossmatch_records_filtered_tablesample(
    repo: tasks_repository.Repository,
    raw_table: str,
    pg_storage: PostgresTestStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks_repository.repository, "_TABLESAMPLE_MIN_ROWS_PER_LIMIT", 1)

    ids, eligible, total = repo.sample_crossmatch_records(
        raw_table, 5, sql_row_filter.row_filter_clause("dec IS NOT NULL")
    )

    assert total == ROW_COUNT and len(ids) == 5 and 0 < eligible <= ROW_COUNT
    rows = pg_storage.get_storage().query(
        f'SELECT dec FROM rawdata."{raw_table}" WHERE hyperleda_internal_id = ANY(%s)', params=[ids]
    )
    assert len(rows) == 5 and all(row["dec"] is not None for row in rows)

    assert repo.sample_crossmatch_records(raw_table, 5, sql_row_filter.row_filter_clause("dec > 1000")) == (
        [],
        0,
        ROW_COUNT,
    )


def test_sample_rawdata_unanalyzed_table_uses_small_path(
    repo: tasks_repository.Repository, raw_table: str, pg_storage: PostgresTestStorage
) -> None:
    estimate = pg_storage.get_storage().query_one(
        "SELECT reltuples FROM pg_class WHERE oid = to_regclass(%s)", params=[f"rawdata.{raw_table}"]
    )
    assert estimate["reltuples"] <= 0

    assert len(repo.sample_rawdata(raw_table, ["ra"], 3)) == 3


def test_preview_upload_end_to_end(repo: tasks_repository.Repository, raw_table: str) -> None:
    task = StructuredCatalogUploadTask(structlog.get_logger(), repo=repo)

    response = task.preview(
        adminapi.PreviewStructuredUploadRequest(
            catalog="icrs",
            table_name=raw_table,
            limit=200,
            expressions={
                "ra": 'col("ra")',
                "dec": 'col("dec")',
                "e_ra": 'col("missing")',
                "e_dec": "1 +",
            },
        )
    )

    assert len(response.rows) == ROW_COUNT
    skipped = [row for row in response.rows if row.skipped_reason is not None]
    assert len(skipped) == ROW_COUNT // 10
    assert all(row.skipped_reason == "null in dec" for row in skipped)
    computed = [row for row in response.rows if row.skipped_reason is None]
    assert all(set(row.outputs) == {"ra", "dec"} for row in computed)
    assert {error.field for error in response.errors} == {"e_ra", "e_dec"}
    response.model_dump_json()


def test_preview_upload_text_expression(repo: tasks_repository.Repository, raw_table: str) -> None:
    task = StructuredCatalogUploadTask(structlog.get_logger(), repo=repo)

    response = task.preview(
        adminapi.PreviewStructuredUploadRequest(
            catalog="designation",
            table_name=raw_table,
            limit=3,
            expressions={"design": '"SDSS J" + zfill(str(floor(col("ra") / deg / 15)), 2)'},
        )
    )

    assert not response.errors
    assert len(response.rows) == 3
    assert all(str(row.outputs["design"]).startswith("SDSS J") for row in response.rows)


def test_preview_upload_reports_foreign_key_violation(
    repo: tasks_repository.Repository, raw_table: str, pg_storage: PostgresTestStorage
) -> None:
    task = StructuredCatalogUploadTask(structlog.get_logger(), repo=repo)

    response = task.preview(
        adminapi.PreviewStructuredUploadRequest(
            catalog="nature",
            table_name=raw_table,
            limit=3,
            expressions={"type_name": '"NOT_A_REAL_TYPE"'},
        )
    )

    assert len(response.errors) == 1
    assert response.errors[0].field == "type_name"
    assert "foreign key violation" in response.errors[0].message
    assert len(response.rows) == 3
    assert all(row.outputs["type_name"] == "NOT_A_REAL_TYPE" for row in response.rows)

    remaining = pg_storage.get_storage().query(
        "SELECT record_id FROM nature.data WHERE record_id = ANY(%s)",
        params=[[row.record_id for row in response.rows]],
    )
    assert remaining == []
