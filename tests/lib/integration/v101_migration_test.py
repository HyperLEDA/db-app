import argparse
import contextlib
import hashlib
import io
import os
import pathlib
import re
import subprocess
import uuid
from collections.abc import Generator, Mapping, Sequence

import pgmigrate
import psycopg
import pytest
import sqlparse.engine.grouping as sqlparse_grouping

from app.lib.storage import postgres
from tests.lib.postgres import PostgresTestStorage

_TEST_DB = "v101_migration_test"
_LIVE_PROD_PORT = 6432
_UUID_ALPHA = "6381dbe5-1a87-9eef-9861-909641189bc4"
_LEGACY_ALPHA = "legacy-row-1"
_UUID_BETA = "cc78cdbd-573d-cc4e-2c25-c34934616290"
_NOTICE_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\] NOTICE:\s+V101 ")
_CHILD_TABLES: tuple[tuple[str, str], ...] = (
    ("layer0", "crossmatch"),
    ("layer0", "crossmatch_candidates"),
    ("layer0", "crossmatch_choices"),
    ("icrs", "data"),
    ("designation", "data"),
    ("cz", "data"),
    ("nature", "data"),
    ("note", "data"),
    ("photometry", "total"),
    ("photometry", "ellipse"),
)
_LAYER2_VIEWS = (
    "notes",
    "designations",
)


def _repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[3]


def _assert_isolated_port(port: int) -> None:
    if port == _LIVE_PROD_PORT:
        raise RuntimeError("refusing to use localhost:6432; V101 tests must use the isolated testcontainer")


def _admin_config(pg_storage: PostgresTestStorage, dbname: str) -> postgres.PgStorageConfig:
    _assert_isolated_port(pg_storage.config.port)
    return postgres.PgStorageConfig(
        endpoint=pg_storage.config.endpoint,
        port=pg_storage.config.port,
        user=pg_storage.config.user,
        password=pg_storage.config.password,
        dbname=dbname,
    )


def _connect(config: postgres.PgStorageConfig) -> psycopg.Connection[dict[str, object]]:
    return psycopg.connect(
        host=config.endpoint,
        port=config.port,
        user=config.user,
        password=config.password,
        dbname=config.dbname,
        autocommit=True,
        row_factory=psycopg.rows.dict_row,
    )


def _query(
    conn: psycopg.Connection[dict[str, object]],
    query: str,
    params: Sequence[object] | None = None,
) -> list[dict[str, object]]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        if cur.description is None:
            return []
        return list(cur.fetchall())


def _query_one(
    conn: psycopg.Connection[dict[str, object]],
    query: str,
    params: Sequence[object] | None = None,
) -> dict[str, object]:
    rows = _query(conn, query, params)
    assert len(rows) == 1
    return rows[0]


def _exec(
    conn: psycopg.Connection[dict[str, object]],
    query: str,
    params: Sequence[object] | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(query, params)


def _drop_test_database(pg_storage: PostgresTestStorage) -> None:
    admin = _admin_config(pg_storage, "postgres")
    with _connect(admin) as conn:
        _exec(
            conn,
            """
            SELECT pg_terminate_backend(pid)
            FROM pg_stat_activity
            WHERE datname = %s AND pid <> pg_backend_pid()
            """,
            [_TEST_DB],
        )
        _exec(conn, f'DROP DATABASE IF EXISTS "{_TEST_DB}"')


def _create_test_database(pg_storage: PostgresTestStorage) -> postgres.PgStorageConfig:
    _drop_test_database(pg_storage)
    admin = _admin_config(pg_storage, "postgres")
    with _connect(admin) as conn:
        _exec(conn, f'CREATE DATABASE "{_TEST_DB}" OWNER {pg_storage.config.user}')

    config = _admin_config(pg_storage, _TEST_DB)
    with _connect(config) as conn:
        _exec(conn, "CREATE EXTENSION IF NOT EXISTS postgis")
        _exec(conn, "CREATE EXTENSION IF NOT EXISTS pg_trgm")
    return config


def _migrate(config: postgres.PgStorageConfig, target: str) -> None:
    sqlparse_grouping.MAX_GROUPING_DEPTH = None
    sqlparse_grouping.MAX_GROUPING_TOKENS = None
    args = argparse.Namespace(
        target=target,
        conn=config.get_dsn(),
        base_dir=str(_repo_root() / "postgres"),
        force_mixed=True,
    )
    pg_config = pgmigrate.get_config(str(_repo_root() / "postgres"), args)
    try:
        pgmigrate.migrate(pg_config)
    finally:
        conn = pg_config.conn_instance
        if conn is not None and conn.closed == 0:
            conn.close()


def _apply_dataviews_schema(config: postgres.PgStorageConfig) -> None:
    # V035 issues CREATE ROLE db_researcher, which is cluster-wide and already present from the session database.
    with _connect(config) as conn:
        _exec(conn, "CREATE SCHEMA dataviews")
        role = _query_one(
            conn,
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'db_researcher') AS present",
        )
        if not role["present"]:
            _exec(conn, "CREATE ROLE db_researcher")
        _exec(conn, "GRANT USAGE, CREATE ON SCHEMA dataviews TO db_researcher")
        _exec(
            conn,
            """
            INSERT INTO public.schema_version (version, description, installed_by)
            VALUES (35, 'dataviews schema', %s)
            """,
            [config.user],
        )


def _migrate_to_v100(config: postgres.PgStorageConfig) -> None:
    _migrate(config, "34")
    _apply_dataviews_schema(config)
    _migrate(config, "100")


def _md5_uuid(value: str) -> uuid.UUID:
    return uuid.UUID(hashlib.md5(value.encode("utf-8")).hexdigest())


def _populate_pre_v101(conn: psycopg.Connection[dict[str, object]]) -> dict[str, object]:
    bib = _query_one(
        conn,
        """
        INSERT INTO common.bib (code, year, author, title)
        VALUES ('2020TEST....1A', 2020, ARRAY['Tester'], 'V101 migration fixture')
        RETURNING id
        """,
    )
    bib_id = int(bib["id"])
    _exec(conn, "INSERT INTO common.pgc (id) VALUES (100), (200)")

    alpha = _query_one(
        conn,
        """
        INSERT INTO layer0.tables (bib, table_name, datatype)
        VALUES (%s, 'table_alpha', 'regular')
        RETURNING id
        """,
        [bib_id],
    )
    beta = _query_one(
        conn,
        """
        INSERT INTO layer0.tables (bib, table_name, datatype)
        VALUES (%s, 'Mixed_Beta', 'regular')
        RETURNING id
        """,
        [bib_id],
    )
    alpha_id = int(alpha["id"])
    beta_id = int(beta["id"])
    assert alpha_id < beta_id

    _exec(
        conn,
        """
        CREATE TABLE rawdata.table_alpha (
            hyperleda_internal_id text NOT NULL PRIMARY KEY,
            ra double precision,
            name text
        )
        """,
    )
    _exec(
        conn,
        """
        CREATE TABLE rawdata."Mixed_Beta" (
            hyperleda_internal_id text NOT NULL PRIMARY KEY,
            ra double precision,
            name text
        )
        """,
    )
    _exec(
        conn,
        """
        INSERT INTO rawdata.table_alpha (hyperleda_internal_id, ra, name)
        VALUES (%s, 10.5, 'alpha-uuid'), (%s, 11.5, 'alpha-legacy')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA],
    )
    _exec(
        conn,
        """
        INSERT INTO rawdata."Mixed_Beta" (hyperleda_internal_id, ra, name)
        VALUES (%s, 20.5, 'beta-uuid')
        """,
        [_UUID_BETA],
    )

    _exec(
        conn,
        "SELECT meta.setparams('rawdata', 'table_alpha', "
        '\'{"description": "Alpha raw table", "ucd": "meta.table"}\'::json)',
    )
    _exec(
        conn,
        "SELECT meta.setparams('rawdata', 'table_alpha', 'ra', "
        '\'{"description": "Right ascension", "unit": "deg", "ucd": "pos.eq.ra"}\'::json)',
    )
    _exec(
        conn,
        "SELECT meta.setparams('rawdata', 'table_alpha', 'name', "
        '\'{"description": "Object name", "ucd": "meta.id"}\'::json)',
    )
    _exec(conn, "CREATE INDEX table_alpha_ra_idx ON rawdata.table_alpha (ra)")
    _exec(conn, "CREATE INDEX table_alpha_internal_id_idx ON rawdata.table_alpha (hyperleda_internal_id)")
    _exec(conn, "GRANT SELECT ON rawdata.table_alpha TO db_reader")

    _exec(
        conn,
        """
        INSERT INTO layer0.records (id, table_id, pgc) VALUES
            (%s, %s, 100),
            (%s, %s, NULL),
            (%s, %s, 200)
        """,
        [_UUID_ALPHA, alpha_id, _LEGACY_ALPHA, alpha_id, _UUID_BETA, beta_id],
    )
    _exec(
        conn,
        """
        INSERT INTO layer0.crossmatch (record_id, triage_status) VALUES
            (%s, 'resolved'),
            (%s, 'pending'),
            (%s, 'resolved')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO layer0.crossmatch_candidates (record_id, pgc) VALUES
            (%s, 100),
            (%s, NULL),
            (%s, 200)
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO layer0.crossmatch_choices (record_id, pgc) VALUES
            (%s, 100),
            (%s, NULL),
            (%s, 200)
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO icrs.data (record_id, ra, dec, e_ra, e_dec) VALUES
            (%s, 10.5, -5.0, 0.1, 0.1),
            (%s, 11.5, -6.0, 0.1, 0.1),
            (%s, 20.5, 15.0, 0.2, 0.2)
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO designation.data (record_id, design) VALUES
            (%s, 'NGC ALPHA'),
            (%s, 'LEGACY NAME'),
            (%s, 'NGC BETA')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO cz.data (record_id, cz, e_cz, method) VALUES
            (%s, 1200.0, 10.0, 'emission'),
            (%s, 800.0, 20.0, 'unknown'),
            (%s, 2500.0, 15.0, 'absorption')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO nature.data (record_id, type_name) VALUES
            (%s, 'G'),
            (%s, 'G'),
            (%s, 'G')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO note.data (record_id, note) VALUES
            (%s, 'alpha uuid note'),
            (%s, 'legacy note'),
            (%s, 'beta note')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO photometry.total (record_id, band, mag, e_mag, method) VALUES
            (%s, 'B', 12.3, 0.05, 'asymptotic'),
            (%s, 'B', 13.1, 0.06, 'asymptotic'),
            (%s, 'V', 11.8, 0.04, 'asymptotic')
        """,
        [_UUID_ALPHA, _LEGACY_ALPHA, _UUID_BETA],
    )
    _exec(
        conn,
        """
        INSERT INTO photometry.ellipse (record_id, band, method, level, a, isophote) VALUES
            (%s, 'B', 'isophotal', NULL, 12.0, 25.0),
            (%s, 'B', 'asymptotic', 50.0, 14.0, NULL)
        """,
        [_UUID_ALPHA, _UUID_ALPHA],
    )

    _exec(
        conn,
        """
        CREATE VIEW dataviews.recordview AS
        SELECT
            r.pgc,
            r.id AS record_id,
            r.table_id,
            t.table_name,
            t.datatype,
            t.status,
            t.bib,
            b.code,
            b.year,
            b.author,
            b.title
        FROM layer0.records AS r
        LEFT JOIN layer0.tables AS t ON r.table_id = t.id
        LEFT JOIN common.bib AS b ON t.bib = b.id
        """,
    )
    _exec(conn, "GRANT SELECT ON dataviews.recordview TO db_reader")
    _exec(
        conn,
        """
        CREATE VIEW dataviews.researcher_stacked_view AS
        SELECT rv.record_id, rv.pgc, rv.table_name, cz.cz, cz.e_cz
        FROM dataviews.recordview AS rv
        JOIN cz.data AS cz USING (record_id)
        """,
    )
    _exec(conn, "GRANT SELECT ON dataviews.researcher_stacked_view TO db_reader")

    records = _query(conn, "SELECT id, table_id, pgc FROM layer0.records ORDER BY table_id ASC, id ASC")
    id_map = {str(row["id"]): index for index, row in enumerate(records, start=1)}
    pre_indexes = _query(
        conn,
        """
        SELECT n.nspname AS schema_name, c.relname AS table_name, ic.relname AS index_name
        FROM pg_index ix
        JOIN pg_class c ON c.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class ic ON ic.oid = ix.indexrelid
        JOIN pg_am am ON am.oid = ic.relam
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ix.indkey[0]
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND ix.indnatts = 1
          AND NOT ix.indisunique
          AND ix.indpred IS NULL
          AND ix.indexprs IS NULL
          AND am.amname = 'btree'
          AND a.attname = 'record_id'
          AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid)
        """,
    )
    return {
        "alpha_id": alpha_id,
        "beta_id": beta_id,
        "id_map": id_map,
        "record_count": len(records),
        "pre_record_id_indexes": pre_indexes,
        "records": records,
    }


def _column_type(conn: psycopg.Connection[dict[str, object]], schema: str, table: str, column: str) -> str:
    row = _query_one(
        conn,
        """
        SELECT format_type(a.atttypid, a.atttypmod) AS data_type
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s AND NOT a.attisdropped
        """,
        [schema, table, column],
    )
    return str(row["data_type"])


def _index_names(conn: psycopg.Connection[dict[str, object]], schema: str, table: str) -> set[str]:
    rows = _query(
        conn,
        """
        SELECT ic.relname AS index_name
        FROM pg_index ix
        JOIN pg_class c ON c.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class ic ON ic.oid = ix.indexrelid
        WHERE n.nspname = %s AND c.relname = %s
        """,
        [schema, table],
    )
    return {str(row["index_name"]) for row in rows}


def _has_fk_to_records(conn: psycopg.Connection[dict[str, object]], schema: str, table: str) -> bool:
    row = _query_one(
        conn,
        """
        SELECT EXISTS (
            SELECT 1
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s
              AND c.relname = %s
              AND con.contype = 'f'
              AND con.confrelid = 'layer0.records'::regclass
        ) AS present
        """,
        [schema, table],
    )
    return bool(row["present"])


@pytest.fixture(scope="module")
def v101_run(pg_storage: PostgresTestStorage) -> Generator[dict[str, object]]:
    config = _create_test_database(pg_storage)
    stderr_text = ""
    snapshot: dict[str, object] = {}
    try:
        _migrate_to_v100(config)
        with _connect(config) as conn:
            snapshot = _populate_pre_v101(conn)
            version = _query_one(conn, "SELECT MAX(version) AS version FROM public.schema_version")
            assert int(version["version"]) == 100
            assert _column_type(conn, "layer0", "records", "id") == "text"

        stderr_buffer = io.StringIO()
        with contextlib.redirect_stderr(stderr_buffer):
            postgres.apply(config)
        stderr_text = stderr_buffer.getvalue()

        with _connect(config) as conn:
            version = _query_one(conn, "SELECT MAX(version) AS version FROM public.schema_version")
            assert int(version["version"]) == 101

        snapshot["config"] = config
        snapshot["stderr"] = stderr_text
        yield snapshot
    finally:
        _drop_test_database(pg_storage)


def test_v101_streams_live_notices(v101_run: Mapping[str, object]) -> None:
    stderr = str(v101_run["stderr"])
    notice_lines = [line for line in stderr.splitlines() if _NOTICE_RE.search(line)]
    assert notice_lines, stderr
    assert any("V101 prepare:" in line for line in notice_lines)
    assert any("V101 layer0.records:" in line for line in notice_lines)
    assert any("V101 rawdata." in line for line in notice_lines)
    assert any("V101 finalize:" in line for line in notice_lines)


def test_v101_rewrites_records_to_contiguous_bigints(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    id_map = v101_run["id_map"]
    assert isinstance(id_map, dict)
    records_before = v101_run["records"]
    assert isinstance(records_before, list)

    with _connect(config) as conn:
        assert _column_type(conn, "layer0", "records", "id") == "bigint"
        rows = _query(conn, "SELECT id, table_id, pgc FROM layer0.records ORDER BY id")
        assert [int(row["id"]) for row in rows] == list(range(1, len(records_before) + 1))
        for before, after in zip(records_before, rows, strict=True):
            assert int(after["id"]) == id_map[str(before["id"])]
            assert int(after["table_id"]) == int(before["table_id"])
            assert after["pgc"] == before["pgc"]


def test_v101_rewrites_rawdata_tables(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    id_map = v101_run["id_map"]
    assert isinstance(id_map, dict)

    with _connect(config) as conn:
        for schema_table, old_ids in (
            ("table_alpha", (_UUID_ALPHA, _LEGACY_ALPHA)),
            ("Mixed_Beta", (_UUID_BETA,)),
        ):
            ident = f'rawdata."{schema_table}"' if schema_table != schema_table.lower() else "rawdata.table_alpha"
            assert _column_type(conn, "rawdata", schema_table, "__record_id") == "bigint"
            assert _column_type(conn, "rawdata", schema_table, "__row_hash") == "uuid"
            columns = {
                str(row["column_name"])
                for row in _query(
                    conn,
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'rawdata' AND table_name = %s
                    """,
                    [schema_table],
                )
            }
            assert "hyperleda_internal_id" not in columns
            assert {"__record_id", "__row_hash", "ra", "name"} <= columns

            pk = _query_one(
                conn,
                """
                SELECT pg_get_constraintdef(con.oid) AS condef
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'rawdata' AND c.relname = %s AND con.contype = 'p'
                """,
                [schema_table],
            )
            assert "PRIMARY KEY (__record_id)" in str(pk["condef"])

            unique = _query(
                conn,
                """
                SELECT pg_get_constraintdef(con.oid) AS condef
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'rawdata' AND c.relname = %s AND con.contype = 'u'
                """,
                [schema_table],
            )
            assert any("__row_hash" in str(row["condef"]) for row in unique)

            default = _query_one(
                conn,
                """
                SELECT pg_get_expr(d.adbin, d.adrelid) AS default_expr, a.attnotnull
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE n.nspname = 'rawdata' AND c.relname = %s AND a.attname = '__record_id'
                """,
                [schema_table],
            )
            assert default["attnotnull"] is True
            assert "nextval('layer0.record_id_seq'" in str(default["default_expr"])

            hash_not_null = _query_one(
                conn,
                """
                SELECT a.attnotnull
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'rawdata' AND c.relname = %s AND a.attname = '__row_hash'
                """,
                [schema_table],
            )
            assert hash_not_null["attnotnull"] is True

            rows = _query(conn, f"SELECT __record_id, __row_hash, ra, name FROM {ident} ORDER BY __record_id")
            assert len(rows) == len(old_ids)

        alpha_rows = _query(
            conn,
            "SELECT __record_id, __row_hash::text AS row_hash, ra, name FROM rawdata.table_alpha ORDER BY __record_id",
        )
        by_name = {str(row["name"]): row for row in alpha_rows}
        assert int(by_name["alpha-uuid"]["__record_id"]) == id_map[_UUID_ALPHA]
        assert str(by_name["alpha-uuid"]["row_hash"]) == _UUID_ALPHA
        assert float(by_name["alpha-uuid"]["ra"]) == 10.5
        assert int(by_name["alpha-legacy"]["__record_id"]) == id_map[_LEGACY_ALPHA]
        assert str(by_name["alpha-legacy"]["row_hash"]) == str(_md5_uuid(_LEGACY_ALPHA))
        assert float(by_name["alpha-legacy"]["ra"]) == 11.5

        beta_row = _query_one(
            conn,
            'SELECT __record_id, __row_hash::text AS row_hash, ra, name FROM rawdata."Mixed_Beta"',
        )
        assert int(beta_row["__record_id"]) == id_map[_UUID_BETA]
        assert str(beta_row["row_hash"]) == _UUID_BETA
        assert str(beta_row["name"]) == "beta-uuid"

        table_info = _query_one(
            conn,
            """
            SELECT param
            FROM meta.table_info
            WHERE schema_name = 'rawdata' AND table_name = 'table_alpha'
            """,
        )
        param = table_info["param"]
        assert isinstance(param, dict)
        assert param["description"] == "Alpha raw table"

        ra_info = _query_one(
            conn,
            """
            SELECT param
            FROM meta.column_info
            WHERE schema_name = 'rawdata' AND table_name = 'table_alpha' AND column_name = 'ra'
            """,
        )
        ra_param = ra_info["param"]
        assert isinstance(ra_param, dict)
        assert ra_param["description"] == "Right ascension"
        assert ra_param["unit"] == "deg"
        assert ra_param["ucd"] == "pos.eq.ra"

        alpha_indexes = _index_names(conn, "rawdata", "table_alpha")
        assert "table_alpha_ra_idx" in alpha_indexes
        assert "table_alpha_internal_id_idx" not in alpha_indexes

        privilege = _query_one(
            conn,
            "SELECT has_table_privilege('db_reader', 'rawdata.table_alpha', 'SELECT') AS allowed",
        )
        assert privilege["allowed"] is True


def test_v101_rewrites_child_tables_and_constraints(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    id_map = v101_run["id_map"]
    assert isinstance(id_map, dict)
    mapped_ids = set(id_map.values())

    with _connect(config) as conn:
        for schema, table in _CHILD_TABLES:
            assert _column_type(conn, schema, table, "record_id") == "bigint"
            assert _has_fk_to_records(conn, schema, table)
            rows = _query(conn, f'SELECT record_id FROM "{schema}"."{table}"')
            assert rows
            assert {int(row["record_id"]) for row in rows} <= mapped_ids

        candidates = _query(
            conn,
            "SELECT record_id, pgc FROM layer0.crossmatch_candidates ORDER BY record_id",
        )
        assert any(row["pgc"] is None for row in candidates)
        choices = _query(conn, "SELECT record_id, pgc FROM layer0.crossmatch_choices ORDER BY record_id")
        assert any(row["pgc"] is None for row in choices)

        with pytest.raises(psycopg.errors.CheckViolation):
            _exec(
                conn,
                "INSERT INTO icrs.data (record_id, ra, dec, e_ra, e_dec) VALUES (%s, 500, 0, 0.1, 0.1)",
                [id_map[_UUID_ALPHA]],
            )

        ellipse_unique = _query(
            conn,
            """
            SELECT pg_get_constraintdef(con.oid) AS condef
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'photometry' AND c.relname = 'ellipse' AND con.contype = 'u'
            """,
        )
        assert any("NULLS NOT DISTINCT" in str(row["condef"]) for row in ellipse_unique)

        with pytest.raises(psycopg.errors.UniqueViolation):
            _exec(
                conn,
                """
                INSERT INTO photometry.ellipse (record_id, band, method, level, a, isophote)
                VALUES (%s, 'B', 'isophotal', NULL, 12.5, 25.0)
                """,
                [id_map[_UUID_ALPHA]],
            )


def test_v101_drops_redundant_record_id_indexes(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    pre_indexes = v101_run["pre_record_id_indexes"]
    assert isinstance(pre_indexes, list)
    assert pre_indexes

    with _connect(config) as conn:
        remaining = _query(
            conn,
            """
            SELECT n.nspname AS schema_name, c.relname AS table_name, ic.relname AS index_name
            FROM pg_index ix
            JOIN pg_class c ON c.oid = ix.indrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_class ic ON ic.oid = ix.indexrelid
            JOIN pg_am am ON am.oid = ic.relam
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ix.indkey[0]
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND ix.indnatts = 1
              AND NOT ix.indisunique
              AND ix.indpred IS NULL
              AND ix.indexprs IS NULL
              AND am.amname = 'btree'
              AND a.attname = 'record_id'
              AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid)
            """,
        )
        remaining_names = {str(row["index_name"]) for row in remaining}
        pre_names = {str(row["index_name"]) for row in pre_indexes}
        assert pre_names
        assert remaining_names.isdisjoint(pre_names)

        record_indexes = _index_names(conn, "layer0", "records")
        assert "layer0_records_id_pgc_not_null" in record_indexes
        designation_indexes = _index_names(conn, "designation", "data")
        assert "data_design_idx" in designation_indexes


def test_v101_restores_views_with_bigint_record_ids(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    id_map = v101_run["id_map"]
    assert isinstance(id_map, dict)

    with _connect(config) as conn:
        for view_name in _LAYER2_VIEWS:
            exists = _query_one(
                conn,
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.views
                    WHERE table_schema = 'layer2' AND table_name = %s
                ) AS present
                """,
                [view_name],
            )
            assert exists["present"] is True
            _query(conn, f'SELECT * FROM layer2."{view_name}" LIMIT 5')

        notes = _query(conn, "SELECT pgc, note FROM layer2.notes ORDER BY note")
        assert {str(row["note"]) for row in notes} == {"alpha uuid note", "legacy note", "beta note"}

        recordview = _query(conn, "SELECT record_id, pgc, table_name FROM dataviews.recordview ORDER BY record_id")
        assert [int(row["record_id"]) for row in recordview] == [1, 2, 3]
        assert _column_type(conn, "dataviews", "recordview", "record_id") == "bigint"

        stacked = _query(
            conn,
            "SELECT record_id, cz, table_name FROM dataviews.researcher_stacked_view ORDER BY record_id",
        )
        assert len(stacked) == 3
        assert _column_type(conn, "dataviews", "researcher_stacked_view", "record_id") == "bigint"
        assert {int(row["record_id"]) for row in stacked} == set(id_map.values())
        stacked_priv = _query_one(
            conn,
            "SELECT has_table_privilege('db_reader', 'dataviews.researcher_stacked_view', 'SELECT') AS allowed",
        )
        assert stacked_priv["allowed"] is True


def test_v101_assigns_next_record_id_and_cleans_helpers(v101_run: Mapping[str, object]) -> None:
    config = v101_run["config"]
    assert isinstance(config, postgres.PgStorageConfig)
    record_count = int(v101_run["record_count"])

    with _connect(config) as conn:
        inserted = _query_one(
            conn,
            """
            INSERT INTO rawdata.table_alpha (__row_hash, ra, name)
            VALUES ('aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee', 12.0, 'new-row')
            RETURNING __record_id
            """,
        )
        assert int(inserted["__record_id"]) == record_count + 1

        leftover_funcs = _query(
            conn,
            """
            SELECT n.nspname, p.proname
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE p.proname LIKE '\\_\\_v101\\_%' ESCAPE '\\'
            """,
        )
        leftover_tables = _query(
            conn,
            """
            SELECT n.nspname, c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname LIKE '%\\_\\_v101\\_%' ESCAPE '\\'
            """,
        )
        assert leftover_funcs == []
        assert leftover_tables == []


def test_schemalint_passes_on_migrated_leda_schema(pg_storage: PostgresTestStorage) -> None:
    _assert_isolated_port(pg_storage.config.port)
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": pg_storage.config.endpoint,
            "PGPORT": str(pg_storage.config.port),
            "PGUSER": pg_storage.config.user,
            "PGPASSWORD": pg_storage.config.password,
            "PGDATABASE": pg_storage.config.dbname,
        }
    )
    result = subprocess.run(
        ["bunx", "schemalint@2.3.2"],
        cwd=_repo_root(),
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
