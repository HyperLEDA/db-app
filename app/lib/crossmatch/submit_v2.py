from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from psycopg import sql

from app.lib.crossmatch import rules as crossmatch_rules
from app.lib.crossmatch.matching import angular_distance_deg
from app.lib.crossmatch.rules.base import SubmitRule
from app.lib.crossmatch.submit import PREWARM_THRESHOLD, AssignRecordPgcsPreconditionError, _prewarm, drop_submit_plan
from app.lib.storage import postgres, sql_row_filter

Outcome = Literal["new", "existing", "manual"]

SUBMIT_PLAN_BATCH_V2 = sql.SQL(
    """
    WITH batch AS (
        SELECT
            r.ctid AS rid,
            p.pgc IS NULL AS is_new,
            p.is_manual,
            COALESCE(p.pgc, nextval(pg_get_serial_sequence('common.pgc', 'id'))::int) AS pgc
        FROM submit_plan p
        JOIN layer0.records r ON r.ctid = p.rid
        WHERE p.n > %s AND p.n <= %s AND r.id = p.record_id AND r.pgc IS NULL
        FOR UPDATE OF r
    ),
    minted AS (
        INSERT INTO common.pgc (id) SELECT pgc FROM batch WHERE is_new
    ),
    updated AS (
        UPDATE layer0.records r
        SET pgc = b.pgc
        FROM batch b
        WHERE r.ctid = b.rid
        RETURNING r.pgc, b.is_new, b.is_manual
    ),
    changes AS (
        INSERT INTO common.pgc_changes (pgc) SELECT DISTINCT pgc FROM updated
    )
    SELECT
        COUNT(*) FILTER (WHERE is_new AND NOT is_manual)::int AS new,
        COUNT(*) FILTER (WHERE NOT is_new AND NOT is_manual)::int AS existing,
        COUNT(*) FILTER (WHERE is_manual)::int AS manual
    FROM updated
    """
)


@dataclass(frozen=True)
class SubmitV2Selection:
    table_name: str
    include_manual: bool
    accept_mode: crossmatch_rules.AcceptMode
    rules_mode: crossmatch_rules.RulesMode
    rules: tuple[tuple[str, SubmitRule], ...]
    row_filter: sql.Composable | None = None


@dataclass(frozen=True)
class SubmitV2Decision:
    record_id: str
    outcome: Outcome
    pgc: int | None
    candidates: list[int]
    surviving_pgcs: list[int]
    rules: dict[str, bool] | None


def selection_from(
    *,
    table_name: str,
    include_manual: bool,
    accept_mode: crossmatch_rules.AcceptMode,
    rules_mode: crossmatch_rules.RulesMode,
    rules: Mapping[str, Mapping[str, object]],
    row_filter: str | None,
) -> SubmitV2Selection:
    parsed = crossmatch_rules.parse_rules(rules)
    return SubmitV2Selection(
        table_name=table_name,
        include_manual=include_manual,
        accept_mode=accept_mode,
        rules_mode=rules_mode,
        rules=tuple(zip(rules.keys(), parsed, strict=True)),
        row_filter=sql_row_filter.row_filter_clause(row_filter),
    )


def decide_records(
    storage: postgres.PgStorage,
    selection: SubmitV2Selection,
    record_ids: Sequence[str],
) -> list[SubmitV2Decision]:
    if not record_ids:
        return []

    candidates_by_record = _load_candidates(storage, record_ids)
    choices_by_record = _load_choices(storage, record_ids) if selection.include_manual else {}

    rule_objs = [rule for _, rule in selection.rules]
    auto_ids = [record_id for record_id in record_ids if record_id in candidates_by_record]
    batch = crossmatch_rules.load_pair_batch(storage, selection.table_name, auto_ids, rule_objs)
    combined, per_rule = crossmatch_rules.evaluate_rules(batch, selection.rules, selection.rules_mode)
    survivors = crossmatch_rules.surviving_by_record(batch, combined)
    candidates_present = {str(rid) for rid in batch.record_ids}

    decisions: list[SubmitV2Decision] = []
    for record_id in record_ids:
        manual = _manual_decision(choices_by_record.get(record_id))
        if selection.include_manual and manual is not None:
            _, pgc = manual
            decisions.append(
                SubmitV2Decision(
                    record_id=record_id,
                    outcome="manual",
                    pgc=pgc,
                    candidates=candidates_by_record.get(record_id, []),
                    surviving_pgcs=[] if pgc is None else [pgc],
                    rules=None,
                )
            )
            continue

        if record_id not in candidates_by_record:
            continue

        initial = candidates_by_record[record_id]
        if not initial and record_id not in candidates_present:
            surviving: list[int] = []
        else:
            surviving = survivors.get(record_id, [])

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
                surviving_pgcs=surviving,
                rules=crossmatch_rules.rule_pass_for_survivor(batch, pgc, record_id, per_rule),
            )
        )
    return decisions


def _manual_decision(choices: list[int | None] | None) -> tuple[Outcome, int | None] | None:
    if choices is None:
        return None
    if len(choices) == 1 and choices[0] is None:
        return "manual", None
    non_null = [pgc for pgc in choices if pgc is not None]
    if len(choices) == 1 and len(non_null) == 1:
        return "manual", non_null[0]
    return None


def _load_candidates(storage: postgres.PgStorage, record_ids: Sequence[str]) -> dict[str, list[int]]:
    rows = storage.query(
        """
        SELECT record_id::text AS record_id, pgc
        FROM layer0.crossmatch_candidates
        WHERE record_id = ANY(%s)
        ORDER BY record_id, pgc NULLS FIRST
        """,
        params=[list(record_ids)],
    )
    result: dict[str, list[int]] = defaultdict(list)
    seen_null: set[str] = set()
    for row in rows:
        record_id = str(row["record_id"])
        if row["pgc"] is None:
            seen_null.add(record_id)
            result.setdefault(record_id, [])
            continue
        result[record_id].append(int(row["pgc"]))
    for record_id in seen_null:
        result.setdefault(record_id, [])
    return dict(result)


def _load_choices(storage: postgres.PgStorage, record_ids: Sequence[str]) -> dict[str, list[int | None]]:
    rows = storage.query(
        """
        SELECT record_id::text AS record_id, pgc
        FROM layer0.crossmatch_choices
        WHERE record_id = ANY(%s)
        ORDER BY record_id, pgc NULLS FIRST
        """,
        params=[list(record_ids)],
    )
    result: dict[str, list[int | None]] = defaultdict(list)
    for row in rows:
        result[str(row["record_id"])].append(None if row["pgc"] is None else int(row["pgc"]))
    return dict(result)


def eligible_record_ids_query(table_id: int, selection: SubmitV2Selection) -> sql.Composed:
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

    auto = sql.SQL(
        """
        SELECT r.id::text AS record_id, r.ctid AS rid
        FROM layer0.records r
        {raw_join}
        WHERE {predicates}
          AND EXISTS (SELECT 1 FROM layer0.crossmatch_candidates c WHERE c.record_id = r.id)
        """
    ).format(raw_join=raw_join, predicates=sql.SQL(" AND ").join(predicates))

    if not selection.include_manual:
        return sql.SQL("{auto} ORDER BY rid").format(auto=auto)

    manual = sql.SQL(
        """
        SELECT r.id::text AS record_id, r.ctid AS rid
        FROM layer0.records r
        {raw_join}
        WHERE {predicates}
          AND EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id)
        """
    ).format(raw_join=raw_join, predicates=sql.SQL(" AND ").join(predicates))
    return sql.SQL(
        """
        SELECT record_id, rid FROM (
            {auto}
            UNION
            {manual}
        ) x
        ORDER BY rid
        """
    ).format(auto=auto, manual=manual)


def sample_eligible_record_ids(
    storage: postgres.PgStorage, table_id: int, selection: SubmitV2Selection, limit: int
) -> list[str]:
    query = sql.SQL("{base} LIMIT %s").format(base=eligible_record_ids_query(table_id, selection))
    rows = storage.query(query, params=[limit], read_only=True)
    return [str(row["record_id"]) for row in rows]


def count_eligible_record_ids(storage: postgres.PgStorage, table_id: int, selection: SubmitV2Selection) -> int:
    query = sql.SQL("SELECT COUNT(*)::int AS cnt FROM ({base}) e").format(
        base=eligible_record_ids_query(table_id, selection)
    )
    return int(storage.query(query, read_only=True)[0]["cnt"])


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


def preview_rows(storage: postgres.PgStorage, decisions: Sequence[SubmitV2Decision]) -> list[dict[str, Any]]:
    sky_by_record = _load_preview_sky(storage, decisions)
    rows: list[dict[str, Any]] = []
    for decision in decisions:
        sky = sky_by_record.get(decision.record_id, {})
        neighbors = sky.get("neighbors", [])
        rows.append(
            {
                "record_id": decision.record_id,
                "outcome": decision.outcome,
                "pgc": decision.pgc,
                "candidates": [neighbor["pgc"] for neighbor in neighbors],
                "surviving_pgcs": decision.surviving_pgcs,
                "rules": decision.rules,
                "designation": sky.get("designation"),
                "ra": sky.get("ra"),
                "dec": sky.get("dec"),
                "neighbors": neighbors,
            }
        )
    return rows


def _load_preview_sky(storage: postgres.PgStorage, decisions: Sequence[SubmitV2Decision]) -> dict[str, dict[str, Any]]:
    if not decisions:
        return {}

    record_ids = [decision.record_id for decision in decisions]
    record_rows = storage.query(
        """
        SELECT
            r.id::text AS record_id,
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
        str(row["record_id"]): {
            "designation": None if row["designation"] is None else str(row["designation"]),
            "ra": None if row["ra"] is None else float(row["ra"]),
            "dec": None if row["dec"] is None else float(row["dec"]),
        }
        for row in record_rows
    }

    candidate_pgcs = sorted({pgc for decision in decisions for pgc in decision.candidates})
    objects: dict[int, dict[str, Any]] = {}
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
        names = {pgc: design for pgc, obj in objects.items() if (design := obj["design"]) is not None}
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

    sky_by_record: dict[str, dict[str, Any]] = {}
    for decision in decisions:
        record = records.get(decision.record_id, {"designation": None, "ra": None, "dec": None})
        neighbors: list[dict[str, Any]] = []
        record_ra, record_dec = record["ra"], record["dec"]
        for pgc in decision.candidates:
            obj = objects.get(pgc)
            ra = obj["ra"] if obj is not None else None
            dec = obj["dec"] if obj is not None else None
            distance_arcsec: float | None = None
            if record_ra is not None and record_dec is not None and ra is not None and dec is not None:
                distance_arcsec = round(angular_distance_deg(record_ra, record_dec, ra, dec) * 3600.0, 2)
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
                neighbor["distance_arcsec"] if neighbor["distance_arcsec"] is not None else 0.0,
                neighbor["pgc"],
            )
        )
        sky_by_record[decision.record_id] = {
            "designation": record["designation"],
            "ra": record_ra,
            "dec": record_dec,
            "neighbors": neighbors,
        }
    return sky_by_record


def create_submit_plan(
    storage: postgres.PgStorage, table_id: int, selection: SubmitV2Selection, batch_size: int
) -> int:
    storage.exec("DROP TABLE IF EXISTS submit_plan")
    storage.exec(
        """
        CREATE TEMP TABLE submit_plan (
            n bigint PRIMARY KEY,
            rid tid NOT NULL,
            record_id text NOT NULL,
            pgc int NULL,
            is_manual boolean NOT NULL
        )
        """
    )
    storage.exec("SET LOCAL work_mem = '256MB'")

    query = eligible_record_ids_query(table_id, selection)
    offset = 0
    planned = 0
    while True:
        rows = storage.query(
            sql.SQL("{base} OFFSET %s LIMIT %s").format(base=query),
            params=[offset, batch_size],
        )
        if not rows:
            break
        record_ids = [str(row["record_id"]) for row in rows]
        rid_by_id = {str(row["record_id"]): row["rid"] for row in rows}
        decisions = decide_records(storage, selection, record_ids)
        if decisions:
            with storage.get_connection().cursor() as cur:
                with cur.copy("COPY submit_plan (n, rid, record_id, pgc, is_manual) FROM STDIN") as copy:
                    for decision in decisions:
                        planned += 1
                        copy.write_row(
                            (
                                planned,
                                rid_by_id[decision.record_id],
                                decision.record_id,
                                decision.pgc,
                                decision.outcome == "manual",
                            )
                        )
        offset += len(rows)
        if len(rows) < batch_size:
            break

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


def submit_plan_batch(storage: postgres.PgStorage, table_id: int, start: int, stop: int) -> tuple[int, int, int]:
    storage.exec("SET LOCAL synchronous_commit = off")
    storage.exec("SET LOCAL session_replication_role = replica")
    row = storage.query_one(SUBMIT_PLAN_BATCH_V2, params=[start, stop])
    new, existing, manual = int(row["new"]), int(row["existing"]), int(row["manual"])
    if new + existing + manual:
        storage.exec("UPDATE layer0.tables SET modification_dt = now() WHERE id = %s", params=[table_id])
    return new, existing, manual


__all__ = [
    "Outcome",
    "SubmitV2Decision",
    "SubmitV2Selection",
    "count_eligible_record_ids",
    "create_submit_plan",
    "decide_records",
    "drop_submit_plan",
    "preview_decisions",
    "preview_rows",
    "selection_from",
    "submit_plan_batch",
]
