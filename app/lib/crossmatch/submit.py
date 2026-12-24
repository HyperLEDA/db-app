from psycopg import sql

from app.lib.storage import postgres

META = sql.SQL("meta.j")

MULTI_CANDIDATE = sql.SQL(
    """
    COALESCE(
        jsonb_typeof({meta} -> 'candidates') = 'array'
        AND jsonb_array_length({meta} -> 'candidates') > 1,
        false
    )
    """
).format(meta=META)


class AssignRecordPgcsPreconditionError(Exception):
    def __init__(self, sample: list[str], count: int) -> None:
        self.sample = sample
        self.count = count


def assign_record_pgcs(storage: postgres.PgStorage, record_ids: list[str]) -> None:
    if not record_ids:
        return

    invalid_from = sql.SQL(
        """
        FROM submit_staging s
        LEFT JOIN layer0.crossmatch c ON c.record_id = s.record_id
        CROSS JOIN LATERAL (SELECT c.metadata::jsonb AS j) meta
        WHERE c.record_id IS NULL
           OR meta.j ? 'possible_matches'
           OR ({multi})
        """
    ).format(multi=MULTI_CANDIDATE)
    with storage.get_connection().cursor() as cur:
        cur.execute("CREATE TEMP TABLE submit_staging (record_id text PRIMARY KEY) ON COMMIT DROP")
        with cur.copy("COPY submit_staging (record_id) FROM STDIN") as copy:
            for record_id in record_ids:
                copy.write_row((record_id,))

    invalid_rows = storage.query(
        sql.SQL("SELECT s.record_id::text AS record_id {frm} LIMIT 101").format(frm=invalid_from)
    )
    if invalid_rows:
        count_row = storage.query_one(sql.SQL("SELECT COUNT(*)::int AS cnt {frm}").format(frm=invalid_from))
        raise AssignRecordPgcsPreconditionError(
            sample=[row["record_id"] for row in invalid_rows[:100]],
            count=int(count_row["cnt"]),
        )

    storage.exec("SET LOCAL synchronous_commit = off")
    storage.query(
        """
        SELECT r.id
        FROM submit_staging s
        JOIN layer0.crossmatch c ON c.record_id = s.record_id
        JOIN layer0.records r ON r.id = s.record_id
        FOR UPDATE OF r
        """
    )
    storage.exec(
        """
        CREATE TEMP TABLE submit_assign (
            record_id text PRIMARY KEY,
            table_id int NOT NULL,
            pgc int NOT NULL
        ) ON COMMIT DROP
        """
    )
    storage.exec(
        """
        WITH classified AS (
            SELECT
                r.id AS record_id,
                r.table_id,
                CASE
                    WHEN meta.j = '{}'::jsonb THEN NULL
                    WHEN jsonb_typeof(meta.j -> 'candidates') = 'array'
                         AND jsonb_array_length(meta.j -> 'candidates') = 1
                        THEN (meta.j -> 'candidates' -> 0 ->> 'pgc')::int
                    WHEN meta.j ? 'pgc' THEN (meta.j ->> 'pgc')::int
                    ELSE NULL
                END AS existing_pgc,
                meta.j = '{}'::jsonb AS is_new
            FROM submit_staging s
            JOIN layer0.crossmatch c ON c.record_id = s.record_id
            JOIN layer0.records r ON r.id = s.record_id
            CROSS JOIN LATERAL (SELECT c.metadata::jsonb AS j) meta
            WHERE r.pgc IS NULL
              AND (
                    meta.j = '{}'::jsonb
                    OR (
                        jsonb_typeof(meta.j -> 'candidates') = 'array'
                        AND jsonb_array_length(meta.j -> 'candidates') = 1
                    )
                    OR meta.j ? 'pgc'
              )
        ),
        new_rows AS (
            SELECT record_id, row_number() OVER (ORDER BY record_id) AS rn
            FROM classified
            WHERE is_new
        ),
        minted AS (
            INSERT INTO common.pgc (id)
            SELECT nextval(pg_get_serial_sequence('common.pgc', 'id'))
            FROM new_rows
            RETURNING id
        ),
        minted_rn AS (
            SELECT id, row_number() OVER (ORDER BY id) AS rn FROM minted
        )
        INSERT INTO submit_assign (record_id, table_id, pgc)
        SELECT c.record_id, c.table_id, COALESCE(c.existing_pgc, m.id)
        FROM classified c
        LEFT JOIN new_rows n ON n.record_id = c.record_id
        LEFT JOIN minted_rn m ON m.rn = n.rn
        """
    )

    missing = storage.query(
        """
        SELECT a.record_id::text AS record_id
        FROM submit_assign a
        WHERE NOT EXISTS (SELECT 1 FROM common.pgc p WHERE p.id = a.pgc)
        LIMIT 101
        """
    )
    if missing:
        count_row = storage.query_one(
            """
            SELECT COUNT(*)::int AS cnt
            FROM submit_assign a
            WHERE NOT EXISTS (SELECT 1 FROM common.pgc p WHERE p.id = a.pgc)
            """
        )
        raise AssignRecordPgcsPreconditionError(
            sample=[row["record_id"] for row in missing[:100]],
            count=int(count_row["cnt"]),
        )

    storage.exec("SET LOCAL session_replication_role = replica")
    storage.exec(
        """
        UPDATE layer0.records r
        SET pgc = a.pgc
        FROM submit_assign a
        WHERE r.id = a.record_id AND r.pgc IS NULL
        """
    )
    storage.exec("INSERT INTO common.pgc_changes (pgc) SELECT DISTINCT pgc FROM submit_assign")
    table_ids = [int(row["table_id"]) for row in storage.query("SELECT DISTINCT table_id FROM submit_assign")]
    if table_ids:
        storage.exec(
            "UPDATE layer0.tables SET modification_dt = now() WHERE id = ANY(%s)",
            params=[table_ids],
        )
