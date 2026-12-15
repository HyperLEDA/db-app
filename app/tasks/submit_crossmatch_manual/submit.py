from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from psycopg import sql

from app.lib.crossmatch.submit import AssignRecordPgcsPreconditionError
from app.lib.storage import postgres, sql_row_filter
from app.tasks.submit_crossmatch.submit import (
    PREWARM_THRESHOLD,
    SUBMIT_PLAN_BATCH,
    _prewarm,
    drop_submit_plan,
)

Outcome = Literal["new", "existing"]


@dataclass(frozen=True)
class SubmitManualSelection:
    table_name: str
    row_filter: sql.Composable | None = None


@dataclass(frozen=True)
class SubmitManualDecision:
    record_id: str
    outcome: Outcome
    pgc: int | None


def selection_from(*, table_name: str, row_filter: str | None) -> SubmitManualSelection:
    return SubmitManualSelection(
        table_name=table_name,
        row_filter=sql_row_filter.row_filter_clause(row_filter),
    )


def eligible_records_query(table_id: int, selection: SubmitManualSelection) -> sql.Composed:
    raw_join: sql.Composable = sql.SQL("")
    predicates: list[sql.Composable] = [
        sql.SQL("r.pgc IS NULL"),
        sql.SQL("r.table_id = {}").format(sql.Literal(table_id)),
    ]
    if selection.row_filter is not None:
        raw_join = sql.SQL("JOIN {raw} raw ON raw.{id_col} = r.id").format(
            raw=sql.SQL("{}.{}").format(sql.Identifier("rawdata"), sql.Identifier(selection.table_name)),
            id_col=sql.Identifier("hyperleda_internal_id"),
        )
        predicates.append(selection.row_filter)
    return sql.SQL(
        """
        SELECT
            r.id::text AS record_id,
            r.ctid AS rid,
            (array_agg(ch.pgc))[1] AS pgc
        FROM layer0.records r
        {raw_join}
        JOIN layer0.crossmatch_choices ch ON ch.record_id = r.id
        WHERE {predicates}
        GROUP BY r.id, r.ctid
        HAVING COUNT(*) = 1
        """
    ).format(raw_join=raw_join, predicates=sql.SQL(" AND ").join(predicates))


def sample_eligible_records(
    storage: postgres.PgStorage, table_id: int, selection: SubmitManualSelection, limit: int
) -> list[SubmitManualDecision]:
    query = sql.SQL("{base} ORDER BY rid LIMIT %s").format(base=eligible_records_query(table_id, selection))
    rows = storage.query(query, params=[limit], read_only=True)
    return [_decision(row) for row in rows]


def count_eligible_records(storage: postgres.PgStorage, table_id: int, selection: SubmitManualSelection) -> int:
    query = sql.SQL("SELECT COUNT(*)::int AS cnt FROM ({base}) e").format(
        base=eligible_records_query(table_id, selection)
    )
    return int(storage.query(query, read_only=True)[0]["cnt"])


def preview_decisions(
    storage: postgres.PgStorage,
    table_id: int,
    selection: SubmitManualSelection,
    sample_size: int,
) -> tuple[list[SubmitManualDecision], int]:
    total_count = count_eligible_records(storage, table_id, selection)
    decisions = sample_eligible_records(storage, table_id, selection, sample_size)
    return decisions, total_count


def preview_rows(storage: postgres.PgStorage, decisions: Sequence[SubmitManualDecision]) -> list[dict[str, Any]]:
    designations = _load_designations(storage, [decision.record_id for decision in decisions])
    return [
        {
            "record_id": decision.record_id,
            "outcome": decision.outcome,
            "pgc": decision.pgc,
            "designation": designations.get(decision.record_id),
        }
        for decision in decisions
    ]


def create_submit_plan(storage: postgres.PgStorage, table_id: int, selection: SubmitManualSelection) -> int:
    storage.exec("DROP TABLE IF EXISTS submit_plan")
    storage.exec(
        """
        CREATE TEMP TABLE submit_plan (
            n bigint PRIMARY KEY,
            rid tid NOT NULL,
            record_id text NOT NULL,
            pgc int NULL
        )
        """
    )
    storage.exec("SET LOCAL work_mem = '256MB'")
    storage.exec(
        sql.SQL(
            """
            INSERT INTO submit_plan (n, rid, record_id, pgc)
            SELECT row_number() OVER (ORDER BY e.rid), e.rid, e.record_id, e.pgc
            FROM ({base}) e
            """
        ).format(base=eligible_records_query(table_id, selection))
    )
    missing_from = sql.SQL(
        """
        FROM submit_plan p
        WHERE p.pgc IS NOT NULL AND NOT EXISTS (SELECT 1 FROM common.pgc g WHERE g.id = p.pgc)
        """
    )
    missing = storage.query(sql.SQL("SELECT p.record_id::text AS record_id {frm} LIMIT 101").format(frm=missing_from))
    if missing:
        count_row = storage.query_one(sql.SQL("SELECT COUNT(*)::int AS cnt {frm}").format(frm=missing_from))
        raise AssignRecordPgcsPreconditionError(
            sample=[row["record_id"] for row in missing[:100]],
            count=int(count_row["cnt"]),
        )
    storage.exec("ANALYZE submit_plan")
    total = int(storage.query_one("SELECT COUNT(*)::int AS cnt FROM submit_plan")["cnt"])
    if total >= PREWARM_THRESHOLD:
        _prewarm(storage)
    return total


def submit_plan_batch(storage: postgres.PgStorage, table_id: int, start: int, stop: int) -> tuple[int, int]:
    storage.exec("SET LOCAL synchronous_commit = off")
    storage.exec("SET LOCAL session_replication_role = replica")
    row = storage.query_one(SUBMIT_PLAN_BATCH, params=[start, stop])
    new, existing = int(row["new"]), int(row["existing"])
    if new + existing:
        storage.exec("UPDATE layer0.tables SET modification_dt = now() WHERE id = %s", params=[table_id])
    return new, existing


def _decision(row: dict[str, Any]) -> SubmitManualDecision:
    pgc = None if row["pgc"] is None else int(row["pgc"])
    outcome: Outcome = "new" if pgc is None else "existing"
    return SubmitManualDecision(record_id=str(row["record_id"]), outcome=outcome, pgc=pgc)


def _load_designations(storage: postgres.PgStorage, record_ids: Sequence[str]) -> dict[str, str]:
    if not record_ids:
        return {}
    rows = storage.query(
        """
        SELECT r.id::text AS record_id, d.design AS designation
        FROM layer0.records r
        LEFT JOIN LATERAL (
            SELECT design FROM designation.data WHERE record_id = r.id LIMIT 1
        ) d ON TRUE
        WHERE r.id = ANY(%s)
        """,
        params=[list(record_ids)],
        read_only=True,
    )
    return {str(row["record_id"]): str(row["designation"]) for row in rows if row["designation"] is not None}


__all__ = [
    "Outcome",
    "SubmitManualDecision",
    "SubmitManualSelection",
    "count_eligible_records",
    "create_submit_plan",
    "drop_submit_plan",
    "preview_decisions",
    "preview_rows",
    "selection_from",
    "submit_plan_batch",
]
