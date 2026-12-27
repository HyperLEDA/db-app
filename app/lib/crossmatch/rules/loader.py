from collections import defaultdict
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt
from astropy import units as u
from psycopg import rows as pg_rows
from psycopg import sql

from app.lib.crossmatch.rules import base, builtins
from app.lib.physics import velocity as phys
from app.lib.storage import postgres, rawdata

PairTuple = tuple[int, int | None, *tuple[object, ...]]

_KMS = u.Unit("km/s")


def _cz_array_to_z(cz: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    if len(cz) == 0:
        return np.array([], dtype=np.float64)
    return np.asarray(phys.heliocentric_cz_to_z(cz * _KMS).to_value(u.dimensionless_unscaled), dtype=np.float64)


def claimed_pgc_column(rules: Sequence[base.SubmitRule]) -> str | None:
    columns = {rule.column for rule in rules if isinstance(rule, builtins.ClaimedPgc)}
    if not columns:
        return None
    if len(columns) > 1:
        raise ValueError("claimed_pgc rules must share a single column")
    column = next(iter(columns))
    if not column.strip():
        raise ValueError("claimed_pgc column must be a non-empty string")
    return column.strip()


def union_deps(rules: Sequence[base.SubmitRule]) -> frozenset[base.RuleDep]:
    deps: set[base.RuleDep] = set()
    for rule in rules:
        deps |= rule.deps()
    return frozenset(deps)


def pair_copy_types(deps: frozenset[base.RuleDep]) -> list[str]:
    col_types = ["int8", "int4"]
    if base.RuleDep.COORDINATES in deps:
        col_types.extend(["float8", "float8", "float8", "float8"])
    if base.RuleDep.NAME in deps:
        col_types.append("bool")
    if base.RuleDep.CLAIMED_PGC in deps:
        col_types.extend(["int8", "bool"])
    if base.RuleDep.REDSHIFT in deps:
        col_types.extend(["float8", "float8"])
    if base.RuleDep.NATURE in deps:
        col_types.extend(["text", "text"])
    return col_types


def _agg(expr: sql.Composable, alias: str, *, grouped: bool) -> sql.Composed:
    if grouped:
        return sql.SQL("MAX({expr}) AS {alias}").format(expr=expr, alias=sql.Identifier(alias))
    return sql.SQL("{expr} AS {alias}").format(expr=expr, alias=sql.Identifier(alias))


def _selects_and_joins(
    rules: Sequence[base.SubmitRule],
) -> tuple[list[sql.Composable], list[sql.Composable], bool]:
    deps = union_deps(rules)
    # designation.data and cz.data are not 1:1 on record_id, so joining them requires grouping per candidate pair.
    grouped = base.RuleDep.NAME in deps or base.RuleDep.REDSHIFT in deps
    pgc_column = claimed_pgc_column(rules) if base.RuleDep.CLAIMED_PGC in deps else None

    selects: list[sql.Composable] = [
        sql.SQL("c.record_id::bigint AS record_id"),
        sql.SQL("c.pgc::integer AS candidate_pgc"),
    ]
    joins: list[sql.Composable] = []

    if base.RuleDep.COORDINATES in deps or base.RuleDep.NAME in deps or base.RuleDep.NATURE in deps:
        joins.append(sql.SQL("LEFT JOIN layer2.objects l2 ON l2.pgc = c.pgc"))

    if base.RuleDep.COORDINATES in deps:
        selects.extend(
            [
                _agg(sql.SQL("icrs.ra::double precision"), "record_ra", grouped=grouped),
                _agg(sql.SQL("icrs.dec::double precision"), "record_dec", grouped=grouped),
                _agg(sql.SQL("l2.ra::double precision"), "candidate_ra", grouped=grouped),
                _agg(sql.SQL("l2.dec::double precision"), "candidate_dec", grouped=grouped),
            ]
        )
        joins.append(sql.SQL("LEFT JOIN icrs.data icrs ON icrs.record_id = c.record_id"))

    if base.RuleDep.NAME in deps:
        selects.append(
            sql.SQL(
                "COALESCE(BOOL_OR(d.design IS NOT NULL AND (d.design = l2.name OR r2.id IS NOT NULL)), false)::boolean"
                " AS same_name"
            )
        )
        joins.extend(
            [
                sql.SQL("LEFT JOIN designation.data d ON d.record_id = c.record_id AND c.pgc IS NOT NULL"),
                sql.SQL("LEFT JOIN designation.data d2 ON d2.design = d.design"),
                sql.SQL("LEFT JOIN layer0.records r2 ON r2.id = d2.record_id AND r2.pgc = c.pgc"),
            ]
        )

    if base.RuleDep.CLAIMED_PGC in deps:
        if pgc_column is None:
            raise ValueError("claimed_pgc column is required")
        col_ident = sql.Identifier(pgc_column)
        selects.append(_agg(sql.SQL("raw.{col}::bigint").format(col=col_ident), "claimed_pgc", grouped=grouped))
        if grouped:
            selects.append(sql.SQL("COALESCE(BOOL_OR(l2c.pgc IS NOT NULL), false)::boolean AS claimed_pgc_exists"))
        else:
            selects.append(sql.SQL("(l2c.pgc IS NOT NULL)::boolean AS claimed_pgc_exists"))
        joins.append(sql.SQL("LEFT JOIN layer2.objects l2c ON l2c.pgc = raw.{col}").format(col=col_ident))

    if base.RuleDep.REDSHIFT in deps:
        selects.extend(
            [
                _agg(sql.SQL("z.cz::double precision"), "record_cz", grouped=grouped),
                _agg(sql.SQL("l2_cz.cz::double precision"), "candidate_cz", grouped=grouped),
            ]
        )
        joins.extend(
            [
                sql.SQL("LEFT JOIN cz.data z ON z.record_id = c.record_id"),
                sql.SQL("LEFT JOIN layer2.cz l2_cz ON l2_cz.pgc = c.pgc"),
            ]
        )

    if base.RuleDep.NATURE in deps:
        selects.extend(
            [
                _agg(sql.SQL("n.type_name::text"), "record_type", grouped=grouped),
                _agg(sql.SQL("l2.objtype::text"), "candidate_type", grouped=grouped),
            ]
        )
        joins.append(sql.SQL("LEFT JOIN nature.data n ON n.record_id = c.record_id"))

    return selects, joins, grouped


def _raw_join(table_name: str, *, inner: bool) -> sql.Composed:
    join_kw = sql.SQL("JOIN") if inner else sql.SQL("LEFT JOIN")
    return sql.SQL("{kw} {raw} raw ON raw.{id_col} = r.id").format(
        kw=join_kw,
        raw=sql.Identifier(rawdata.RAWDATA_SCHEMA, table_name),
        id_col=sql.Identifier(rawdata.INTERNAL_ID_COLUMN_NAME),
    )


# crossmatch_candidates and crossmatch_choices only carry partial indexes on (pgc IS NOT NULL) and (pgc IS NULL),
# so small-table / ID lookups split across both branches to hit those partial indexes instead of seq scanning.
_LATERAL_CANDIDATES = sql.SQL(
    """
    CROSS JOIN LATERAL (
        SELECT c1.record_id, c1.pgc FROM layer0.crossmatch_candidates c1
        WHERE c1.record_id = r.id AND c1.pgc IS NOT NULL
        UNION ALL
        SELECT c2.record_id, c2.pgc FROM layer0.crossmatch_candidates c2
        WHERE c2.record_id = r.id AND c2.pgc IS NULL
    ) c
    """
)


def table_pairs_query(
    table_name: str,
    row_filter: sql.Composable | None,
    rules: Sequence[base.SubmitRule],
    *,
    bulk: bool,
) -> sql.Composed:
    deps = union_deps(rules)
    selects, rule_joins, grouped = _selects_and_joins(rules)

    from_parts: list[sql.Composable] = [sql.SQL("FROM layer0.records r")]
    predicates: list[sql.Composable] = [
        sql.SQL("r.table_id = %s"),
        sql.SQL("r.pgc IS NULL"),
    ]

    if bulk:
        from_parts.append(sql.SQL("JOIN layer0.crossmatch_candidates c ON c.record_id = r.id"))
        predicates.append(sql.SQL("NOT EXISTS (SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id)"))
    else:
        from_parts.append(_LATERAL_CANDIDATES)
        predicates.extend(
            [
                sql.SQL(
                    "NOT EXISTS ("
                    "SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NOT NULL"
                    ")"
                ),
                sql.SQL(
                    "NOT EXISTS ("
                    "SELECT 1 FROM layer0.crossmatch_choices ch WHERE ch.record_id = r.id AND ch.pgc IS NULL"
                    ")"
                ),
            ]
        )

    if row_filter is not None:
        from_parts.append(_raw_join(table_name, inner=True))
        predicates.append(row_filter)
    elif base.RuleDep.CLAIMED_PGC in deps:
        from_parts.append(_raw_join(table_name, inner=False))

    from_parts.extend(rule_joins)
    group_clause = sql.SQL("GROUP BY c.record_id, c.pgc") if grouped else sql.SQL("")

    return sql.SQL(
        """
        SELECT {selects}
        {joins}
        WHERE {predicates}
        {group_clause}
        ORDER BY c.record_id, c.pgc NULLS FIRST
        """
    ).format(
        selects=sql.SQL(", ").join(selects),
        joins=sql.SQL("\n").join(from_parts),
        predicates=sql.SQL(" AND ").join(predicates),
        group_clause=group_clause,
    )


def records_pairs_query(table_name: str, rules: Sequence[base.SubmitRule]) -> sql.Composed:
    deps = union_deps(rules)
    selects, rule_joins, grouped = _selects_and_joins(rules)
    from_parts: list[sql.Composable] = [
        sql.SQL("FROM unnest(%s::bigint[]) AS r(id)"),
        _LATERAL_CANDIDATES,
    ]
    if base.RuleDep.CLAIMED_PGC in deps:
        from_parts.append(_raw_join(table_name, inner=False))
    from_parts.extend(rule_joins)
    group_clause = sql.SQL("GROUP BY c.record_id, c.pgc") if grouped else sql.SQL("")
    return sql.SQL(
        """
        SELECT {selects}
        {joins}
        {group_clause}
        ORDER BY c.record_id, c.pgc NULLS FIRST
        """
    ).format(
        selects=sql.SQL(", ").join(selects),
        joins=sql.SQL("\n").join(from_parts),
        group_clause=group_clause,
    )


def load_records_pairs(
    storage: postgres.PgStorage,
    table_name: str,
    record_ids: Sequence[int],
    rules: Sequence[base.SubmitRule],
) -> tuple[dict[int, list[int]], base.PairBatch]:
    if not record_ids:
        return {}, base.PairBatch(np.array([], dtype=np.int64), np.array([], dtype=np.int64))

    deps = union_deps(rules)
    query = records_pairs_query(table_name, rules)
    conn = storage.get_thread_conn()
    if conn is not None:
        raw_rows = _fetch_tuple_rows(conn, query, list(record_ids))
    else:
        with storage.get_pool().connection() as pooled_conn:
            raw_rows = _fetch_tuple_rows(pooled_conn, query, list(record_ids))

    candidates_by_record: dict[int, list[int]] = {}
    by_record: defaultdict[int, list[int]] = defaultdict(list)
    pair_rows: list[PairTuple] = []
    for row in raw_rows:
        record_id = int(row[0])
        cand_pgc = row[1]
        candidates_by_record.setdefault(record_id, by_record[record_id])
        if cand_pgc is not None:
            by_record[record_id].append(cand_pgc)
            pair_rows.append(row)

    return candidates_by_record, tuples_to_pair_batch(pair_rows, deps)


def _fetch_tuple_rows(conn: postgres.psycopg.Connection, query: sql.Composed, record_ids: list[int]) -> list[PairTuple]:
    with conn.transaction():
        conn.execute("SET LOCAL jit = off")
        with conn.cursor(row_factory=pg_rows.tuple_row) as cur:
            cur.execute(query, [record_ids])
            return list(cur.fetchall())


def tuples_to_pair_batch(pair_rows: Sequence[PairTuple], deps: frozenset[base.RuleDep]) -> base.PairBatch:
    if not pair_rows:
        empty_f64 = np.array([], dtype=np.float64)
        empty_bool = np.array([], dtype=np.bool_)
        empty_i64 = np.array([], dtype=np.int64)
        empty_str = np.array([], dtype=np.str_)
        return base.PairBatch(
            empty_i64,
            empty_i64,
            distance_arcsec=empty_f64 if base.RuleDep.COORDINATES in deps else None,
            same_name=empty_bool if base.RuleDep.NAME in deps else None,
            claimed_pgc=empty_i64 if base.RuleDep.CLAIMED_PGC in deps else None,
            claimed_pgc_exists=empty_bool if base.RuleDep.CLAIMED_PGC in deps else None,
            record_redshift=empty_f64 if base.RuleDep.REDSHIFT in deps else None,
            candidate_redshift=empty_f64 if base.RuleDep.REDSHIFT in deps else None,
            record_type=empty_str if base.RuleDep.NATURE in deps else None,
            candidate_type=empty_str if base.RuleDep.NATURE in deps else None,
        )

    record_ids = np.array([int(row[0]) for row in pair_rows], dtype=np.int64)
    candidate_pgcs = np.array([int(row[1]) for row in pair_rows if row[1] is not None], dtype=np.int64)
    col = 2

    distance_arcsec: npt.NDArray[np.float64] | None = None
    if base.RuleDep.COORDINATES in deps:
        rec_ra = np.array([np.nan if row[col] is None else float(row[col]) for row in pair_rows], dtype=np.float64)
        rec_dec = np.array(
            [np.nan if row[col + 1] is None else float(row[col + 1]) for row in pair_rows],
            dtype=np.float64,
        )
        cand_ra = np.array(
            [np.nan if row[col + 2] is None else float(row[col + 2]) for row in pair_rows],
            dtype=np.float64,
        )
        cand_dec = np.array(
            [np.nan if row[col + 3] is None else float(row[col + 3]) for row in pair_rows],
            dtype=np.float64,
        )
        d_dec = rec_dec - cand_dec
        d_ra = (rec_ra - cand_ra) * np.cos(np.radians((rec_dec + cand_dec) * 0.5))
        distance_arcsec = np.hypot(d_dec, d_ra) * 3600.0
        col += 4

    same_name: npt.NDArray[np.bool_] | None = None
    if base.RuleDep.NAME in deps:
        same_name = np.array([bool(row[col]) for row in pair_rows], dtype=np.bool_)
        col += 1

    claimed_pgc: npt.NDArray[np.int64] | None = None
    claimed_pgc_exists: npt.NDArray[np.bool_] | None = None
    if base.RuleDep.CLAIMED_PGC in deps:
        claimed_pgc = np.array([0 if row[col] is None else int(row[col]) for row in pair_rows], dtype=np.int64)
        claimed_pgc_exists = np.array([bool(row[col + 1]) for row in pair_rows], dtype=np.bool_)
        col += 2

    record_redshift: npt.NDArray[np.float64] | None = None
    candidate_redshift: npt.NDArray[np.float64] | None = None
    if base.RuleDep.REDSHIFT in deps:
        rec_cz = np.array([np.nan if row[col] is None else float(row[col]) for row in pair_rows], dtype=np.float64)
        cand_cz = np.array(
            [np.nan if row[col + 1] is None else float(row[col + 1]) for row in pair_rows],
            dtype=np.float64,
        )
        record_redshift = _cz_array_to_z(rec_cz)
        candidate_redshift = _cz_array_to_z(cand_cz)
        col += 2

    record_type: npt.NDArray[np.str_] | None = None
    candidate_type: npt.NDArray[np.str_] | None = None
    if base.RuleDep.NATURE in deps:
        record_type = np.array(["" if row[col] is None else str(row[col]) for row in pair_rows], dtype=np.str_)
        candidate_type = np.array(
            ["" if row[col + 1] is None else str(row[col + 1]) for row in pair_rows],
            dtype=np.str_,
        )
        col += 2

    return base.PairBatch(
        record_ids,
        candidate_pgcs,
        distance_arcsec=distance_arcsec,
        same_name=same_name,
        claimed_pgc=claimed_pgc,
        claimed_pgc_exists=claimed_pgc_exists,
        record_redshift=record_redshift,
        candidate_redshift=candidate_redshift,
        record_type=record_type,
        candidate_type=candidate_type,
    )
