import contextlib
from collections.abc import Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from psycopg import rows as pg_rows
from psycopg import sql

from app.lib.crossmatch import matching as crossmatch_matching
from app.lib.crossmatch import rules as crossmatch_rules
from app.lib.storage import postgres, rawdata, sql_row_filter

Outcome = Literal["new", "existing"]

_WRITE_BATCH_SQL = """
WITH new_targets AS (
    SELECT
        r.id AS record_id,
        nextval(pg_get_serial_sequence('common.pgc', 'id'))::int AS pgc
    FROM unnest(%s::bigint[]) AS n(record_id)
    JOIN layer0.records r ON r.id = n.record_id
    WHERE r.pgc IS NULL
    ORDER BY r.id
),
minted AS (
    INSERT INTO common.pgc (id)
    SELECT pgc FROM new_targets
),
assignments AS (
    SELECT record_id, pgc, true AS is_new FROM new_targets
    UNION ALL
    SELECT e.record_id, e.pgc, false AS is_new
    FROM unnest(%s::bigint[], %s::int[]) AS e(record_id, pgc)
),
updated AS (
    UPDATE layer0.records r
    SET pgc = a.pgc
    FROM assignments a
    WHERE r.id = a.record_id AND r.pgc IS NULL
    RETURNING r.pgc, a.is_new
),
changes AS (
    INSERT INTO common.pgc_changes (pgc)
    SELECT DISTINCT pgc FROM updated
)
SELECT
    COUNT(*) FILTER (WHERE is_new)::int AS new,
    COUNT(*) FILTER (WHERE NOT is_new)::int AS existing
FROM updated
"""


@dataclass(frozen=True)
class SubmitV2Selection:
    table_name: str
    accept_mode: crossmatch_rules.AcceptMode
    rules_mode: crossmatch_rules.RulesMode
    rules: tuple[tuple[str, crossmatch_rules.SubmitRule], ...]
    row_filter: sql.Composable | None = None


@dataclass(frozen=True)
class SubmitV2Decision:
    record_id: int
    outcome: Outcome
    pgc: int | None
    candidates: list[int]
    rules: dict[str, bool] | None


class SubmitV2Source:
    def __init__(
        self,
        rows_iter: Iterator[crossmatch_rules.PairTuple],
        deps: frozenset[crossmatch_rules.RuleDep],
    ) -> None:
        self._rows_iter = rows_iter
        self._deps = deps
        self._pending: crossmatch_rules.PairTuple | None = None
        self._exhausted = False

    def fetch(self, batch_size: int) -> tuple[list[int], crossmatch_rules.PairBatch] | None:
        if self._exhausted:
            return None

        record_ids: list[int] = []
        pair_rows: list[crossmatch_rules.PairTuple] = []
        current_id: int | None = None

        if self._pending is not None:
            row = self._pending
            self._pending = None
            current_id = int(row[0])
            record_ids.append(current_id)
            if row[1] is not None:
                pair_rows.append(row)

        for row in self._rows_iter:
            record_id = int(row[0])
            if record_id != current_id:
                if len(record_ids) >= batch_size:
                    self._pending = row
                    return record_ids, crossmatch_rules.tuples_to_pair_batch(pair_rows, self._deps)
                current_id = record_id
                record_ids.append(record_id)
            if row[1] is not None:
                pair_rows.append(row)

        self._exhausted = True
        if not record_ids:
            return None
        return record_ids, crossmatch_rules.tuples_to_pair_batch(pair_rows, self._deps)


def selection_from(
    *,
    table_name: str,
    accept_mode: crossmatch_rules.AcceptMode,
    rules_mode: crossmatch_rules.RulesMode,
    rules: Mapping[str, Mapping[str, object]],
    row_filter: str | None,
) -> SubmitV2Selection:
    parsed = crossmatch_rules.parse_rules(rules)
    return SubmitV2Selection(
        table_name=table_name,
        accept_mode=accept_mode,
        rules_mode=rules_mode,
        rules=tuple(zip(rules.keys(), parsed, strict=True)),
        row_filter=sql_row_filter.row_filter_clause(row_filter),
    )


@contextlib.contextmanager
def stream_table_pairs(
    storage: postgres.PgStorage,
    table_id: int,
    selection: SubmitV2Selection,
) -> Generator[SubmitV2Source]:
    rule_objs = [rule for _, rule in selection.rules]
    deps = crossmatch_rules.union_deps(rule_objs)
    select_query = crossmatch_rules.table_pairs_query(
        selection.table_name,
        selection.row_filter,
        rule_objs,
    )
    copy_query = sql.SQL("COPY ({query}) TO STDOUT (FORMAT BINARY)").format(query=select_query)
    col_types = crossmatch_rules.pair_copy_types(deps)

    with storage.get_pool().connection() as conn:
        with conn.transaction():
            conn.execute("SET LOCAL TRANSACTION READ ONLY")
            # Disable LLVM JIT: compiling multi-join plans takes ~2-3s of CPU overhead for zero gain here.
            conn.execute("SET LOCAL jit = off")
            conn.execute("SET LOCAL work_mem = '64MB'")
            with conn.cursor(row_factory=pg_rows.tuple_row) as cur:
                with cur.copy(copy_query, params=[table_id]) as copy:
                    copy.set_types(col_types)
                    yield SubmitV2Source(copy.rows(), deps)


def evaluate_batch(
    selection: SubmitV2Selection,
    record_ids: Sequence[int],
    pair_batch: crossmatch_rules.PairBatch,
) -> tuple[list[int], list[tuple[int, int]]]:
    combined, _ = crossmatch_rules.evaluate_rules(pair_batch, selection.rules, selection.rules_mode)
    survivors = crossmatch_rules.surviving_by_record(pair_batch, combined)

    new_ids: list[int] = []
    existing_pairs: list[tuple[int, int]] = []
    for record_id in record_ids:
        surviving = survivors.get(record_id, [])
        outcome = crossmatch_rules.accept_outcome(len(surviving), selection.accept_mode)
        if outcome == "new":
            new_ids.append(record_id)
        elif outcome == "existing":
            existing_pairs.append((record_id, surviving[0]))
    return new_ids, existing_pairs


def write_submitted_batch(
    storage: postgres.PgStorage,
    new_ids: Sequence[int],
    existing_pairs: Sequence[tuple[int, int]],
) -> tuple[int, int]:
    if not new_ids and not existing_pairs:
        return 0, 0

    existing_ids = [record_id for record_id, _ in existing_pairs]
    existing_pgcs = [pgc for _, pgc in existing_pairs]
    storage.exec("SET LOCAL synchronous_commit = off")
    storage.exec("SET LOCAL jit = off")
    row = storage.query_one(_WRITE_BATCH_SQL, params=[list(new_ids), existing_ids, existing_pgcs])
    return int(row["new"]), int(row["existing"])


def decide_records(
    storage: postgres.PgStorage,
    selection: SubmitV2Selection,
    record_ids: Sequence[int],
) -> list[SubmitV2Decision]:
    if not record_ids:
        return []

    rule_objs = [rule for _, rule in selection.rules]
    candidates_by_record, batch = crossmatch_rules.load_records_pairs(
        storage, selection.table_name, record_ids, rule_objs
    )
    combined, per_rule = crossmatch_rules.evaluate_rules(batch, selection.rules, selection.rules_mode)
    survivors = crossmatch_rules.surviving_by_record(batch, combined)
    pair_index = crossmatch_rules.build_pair_index(batch) if per_rule else {}

    decisions: list[SubmitV2Decision] = []
    for record_id in record_ids:
        initial = candidates_by_record.get(record_id)
        if initial is None:
            continue

        surviving = survivors.get(record_id, []) if initial else []
        outcome_name = crossmatch_rules.accept_outcome(len(surviving), selection.accept_mode)
        if outcome_name is None:
            continue

        pgc = None if outcome_name == "new" else surviving[0]
        auto_outcome: Outcome = "new" if outcome_name == "new" else "existing"
        decisions.append(
            SubmitV2Decision(
                record_id=record_id,
                outcome=auto_outcome,
                pgc=pgc,
                candidates=initial,
                rules=crossmatch_rules.rule_pass_for_survivor(pgc, record_id, per_rule, pair_index),
            )
        )
    return decisions


def eligible_record_ids_query(table_id: int, selection: SubmitV2Selection) -> sql.Composed:
    raw_join: sql.Composable = sql.SQL("")
    predicates: list[sql.Composable] = [
        sql.SQL("r.pgc IS NULL"),
        sql.SQL("r.table_id = {}").format(sql.Literal(table_id)),
    ]
    if selection.row_filter is not None:
        raw_join = sql.SQL("JOIN {raw} raw ON raw.{id_col} = r.id").format(
            raw=sql.Identifier(rawdata.RAWDATA_SCHEMA, selection.table_name),
            id_col=sql.Identifier(rawdata.INTERNAL_ID_COLUMN_NAME),
        )
        predicates.append(selection.row_filter)

    return sql.SQL(
        """
        SELECT r.id AS record_id
        FROM layer0.records r
        {raw_join}
        WHERE {predicates}
          AND (
              EXISTS (SELECT 1 FROM layer0.crossmatch_candidates c WHERE c.record_id = r.id AND c.pgc IS NOT NULL)
              OR EXISTS (SELECT 1 FROM layer0.crossmatch_candidates c WHERE c.record_id = r.id AND c.pgc IS NULL)
          )
          AND NOT EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NULL)
        ORDER BY r.id
        """
    ).format(raw_join=raw_join, predicates=sql.SQL(" AND ").join(predicates))


def _query_read_only_no_jit(
    storage: postgres.PgStorage,
    query: sql.Composed,
    params: Sequence[object] | None = None,
) -> list[dict[str, object]]:
    conn = storage.get_thread_conn()
    if conn is not None:
        with conn.transaction():
            conn.execute("SET LOCAL jit = off")
            with conn.cursor() as cur:
                cur.execute(query, params)
                return list(cur.fetchall())
    with storage.get_pool().connection() as pooled_conn:
        with pooled_conn.transaction():
            pooled_conn.execute("SET LOCAL TRANSACTION READ ONLY")
            pooled_conn.execute("SET LOCAL jit = off")
            with pooled_conn.cursor() as cur:
                cur.execute(query, params)
                return list(cur.fetchall())


def sample_eligible_record_ids(
    storage: postgres.PgStorage, table_id: int, selection: SubmitV2Selection, limit: int
) -> list[int]:
    query = sql.SQL("{base} LIMIT %s").format(base=eligible_record_ids_query(table_id, selection))
    rows = _query_read_only_no_jit(storage, query, params=[limit])
    return [record_id for row in rows if isinstance((record_id := row["record_id"]), int)]


def count_eligible_record_ids(storage: postgres.PgStorage, table_id: int, selection: SubmitV2Selection) -> int:
    raw_join: sql.Composable = sql.SQL("")
    predicates: list[sql.Composable] = [
        sql.SQL("r.pgc IS NULL"),
        sql.SQL("r.table_id = %s"),
    ]
    if selection.row_filter is not None:
        raw_join = sql.SQL("JOIN {raw} raw ON raw.{id_col} = r.id").format(
            raw=sql.Identifier(rawdata.RAWDATA_SCHEMA, selection.table_name),
            id_col=sql.Identifier(rawdata.INTERNAL_ID_COLUMN_NAME),
        )
        predicates.append(selection.row_filter)
    query = sql.SQL(
        """
        SELECT COUNT(*)::int AS cnt
        FROM layer0.records r
        {raw_join}
        WHERE {predicates}
          AND (
              EXISTS (SELECT 1 FROM layer0.crossmatch_candidates c WHERE c.record_id = r.id AND c.pgc IS NOT NULL)
              OR EXISTS (SELECT 1 FROM layer0.crossmatch_candidates c WHERE c.record_id = r.id AND c.pgc IS NULL)
          )
          AND NOT EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NULL)
        """
    ).format(raw_join=raw_join, predicates=sql.SQL(" AND ").join(predicates))
    rows = _query_read_only_no_jit(storage, query, params=[table_id])
    cnt = rows[0]["cnt"]
    return int(cnt) if isinstance(cnt, int) else 0


def preview_decisions(
    storage: postgres.PgStorage,
    table_id: int,
    selection: SubmitV2Selection,
    sample_size: int,
) -> tuple[list[SubmitV2Decision], float, int]:
    total_count = count_eligible_record_ids(storage, table_id, selection)
    record_ids = sample_eligible_record_ids(storage, table_id, selection, sample_size)
    decisions = decide_records(storage, selection, record_ids)
    eligible_percent = round(100.0 * len(decisions) / len(record_ids), 1) if record_ids else 0.0
    return decisions, eligible_percent, total_count


def preview_rows(storage: postgres.PgStorage, decisions: Sequence[SubmitV2Decision]) -> list[dict[str, object]]:
    sky_by_record = _load_preview_sky(storage, decisions)
    rows: list[dict[str, object]] = []
    for decision in decisions:
        sky = sky_by_record.get(decision.record_id, {})
        rows.append(
            {
                "record_id": decision.record_id,
                "outcome": decision.outcome,
                "pgc": decision.pgc,
                "candidates": sky.get("neighbors", []),
                "rules": decision.rules,
                "designation": sky.get("designation"),
                "ra": sky.get("ra"),
                "dec": sky.get("dec"),
            }
        )
    return rows


def _load_preview_sky(
    storage: postgres.PgStorage, decisions: Sequence[SubmitV2Decision]
) -> dict[int, dict[str, object]]:
    if not decisions:
        return {}

    record_ids = [decision.record_id for decision in decisions]
    record_rows = storage.query(
        """
        SELECT
            r.id AS record_id,
            d.design AS designation,
            icrs.ra AS ra,
            icrs.dec AS dec
        FROM layer0.records r
        LEFT JOIN LATERAL (
            SELECT design FROM designation.data WHERE record_id = r.id LIMIT 1
        ) d ON TRUE
        LEFT JOIN icrs.data icrs ON icrs.record_id = r.id
        WHERE r.id = ANY(%s)
        """,
        params=[record_ids],
        read_only=True,
    )
    records = {
        int(row["record_id"]): {
            "designation": None if row["designation"] is None else str(row["designation"]),
            "ra": None if row["ra"] is None else float(row["ra"]),
            "dec": None if row["dec"] is None else float(row["dec"]),
        }
        for row in record_rows
    }

    candidate_pgcs = sorted({pgc for decision in decisions for pgc in decision.candidates})
    objects: dict[int, dict[str, float | str | None]] = {}
    names: dict[int, str] = {}
    if candidate_pgcs:
        object_rows = storage.query(
            """
            SELECT pgc, name, ra, dec
            FROM layer2.objects
            WHERE pgc = ANY(%s)
            """,
            params=[candidate_pgcs],
            read_only=True,
        )
        objects = {
            int(row["pgc"]): {
                "design": None if row["name"] is None else str(row["name"]),
                "ra": None if row["ra"] is None else float(row["ra"]),
                "dec": None if row["dec"] is None else float(row["dec"]),
            }
            for row in object_rows
        }
        names = {pgc: design for pgc, obj in objects.items() if isinstance((design := obj["design"]), str)}
        missing_name_pgcs = [pgc for pgc in candidate_pgcs if pgc not in names]
        if missing_name_pgcs:
            designation_rows = storage.query(
                """
                SELECT DISTINCT ON (pgc) pgc, design
                FROM layer2.designations
                WHERE pgc = ANY(%s)
                ORDER BY
                    pgc,
                    CASE WHEN design ~ '^PGC[[:space:]]' THEN 1 ELSE 0 END,
                    design
                """,
                params=[missing_name_pgcs],
                read_only=True,
            )
            for row in designation_rows:
                names[int(row["pgc"])] = str(row["design"])

    sky_by_record: dict[int, dict[str, object]] = {}
    for decision in decisions:
        record = records.get(decision.record_id, {"designation": None, "ra": None, "dec": None})
        neighbors: list[dict[str, object]] = []
        record_ra = record["ra"]
        record_dec = record["dec"]
        for pgc in decision.candidates:
            obj = objects.get(pgc)
            ra = obj["ra"] if obj is not None else None
            dec = obj["dec"] if obj is not None else None
            distance_arcsec: float | None = None
            if (
                isinstance(record_ra, float)
                and isinstance(record_dec, float)
                and isinstance(ra, float)
                and isinstance(dec, float)
            ):
                distance_arcsec = round(
                    crossmatch_matching.angular_distance_deg(record_ra, record_dec, ra, dec) * 3600.0, 2
                )
            neighbors.append(
                {
                    "pgc": pgc,
                    "ra": ra,
                    "dec": dec,
                    "distance_arcsec": distance_arcsec,
                    "design": names.get(pgc),
                }
            )
        neighbors.sort(
            key=lambda neighbor: (
                neighbor["distance_arcsec"] is None,
                neighbor["distance_arcsec"] if isinstance(neighbor["distance_arcsec"], float) else 0.0,
                int(neighbor["pgc"]) if isinstance(neighbor["pgc"], int) else 0,
            )
        )
        sky_by_record[decision.record_id] = {
            "designation": record["designation"],
            "ra": record_ra,
            "dec": record_dec,
            "neighbors": neighbors,
        }
    return sky_by_record


__all__ = [
    "Outcome",
    "SubmitV2Decision",
    "SubmitV2Selection",
    "SubmitV2Source",
    "count_eligible_record_ids",
    "decide_records",
    "evaluate_batch",
    "preview_decisions",
    "preview_rows",
    "selection_from",
    "stream_table_pairs",
    "write_submitted_batch",
]
