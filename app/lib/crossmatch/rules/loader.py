from collections.abc import Sequence
from typing import Any

import numpy as np
from astropy import units as u
from numpy.typing import NDArray
from psycopg import sql

from app.lib import astronomy
from app.lib.crossmatch.matching import angular_distance_deg
from app.lib.crossmatch.rules.base import PairBatch, RuleDep, SubmitRule
from app.lib.storage import postgres


def _cz_to_z(cz: float | None) -> float:
    if cz is None:
        return np.nan
    return float(astronomy.heliocentric_cz_to_z(float(cz) * u.Unit("km/s")))


def claimed_pgc_column(rules: Sequence[SubmitRule]) -> str | None:
    columns = {rule.column for rule in rules if RuleDep.CLAIMED_PGC in rule.deps()}
    if not columns:
        return None
    if len(columns) > 1:
        raise ValueError("claimed_pgc rules must share a single column")
    column = next(iter(columns))
    if not isinstance(column, str) or not column.strip():
        raise ValueError("claimed_pgc column must be a non-empty string")
    return column.strip()


def union_deps(rules: Sequence[SubmitRule]) -> frozenset[RuleDep]:
    deps: set[RuleDep] = set()
    for rule in rules:
        deps |= rule.deps()
    return frozenset(deps)


def load_pair_batch(
    storage: postgres.PgStorage,
    table_name: str,
    record_ids: Sequence[str],
    rules: Sequence[SubmitRule],
) -> PairBatch:
    if not record_ids:
        return PairBatch(np.array([], dtype=np.str_), np.array([], dtype=np.int64))

    deps = union_deps(rules)
    pgc_column = claimed_pgc_column(rules) if RuleDep.CLAIMED_PGC in deps else None
    select_parts: list[sql.Composable] = [
        sql.SQL("c.record_id::text AS record_id"),
        sql.SQL("c.pgc::bigint AS candidate_pgc"),
    ]
    joins: list[sql.Composable] = [
        sql.SQL("FROM layer0.crossmatch_candidates c"),
        sql.SQL("JOIN layer0.records r ON r.id = c.record_id"),
    ]

    if RuleDep.COORDINATES in deps:
        select_parts.extend(
            [
                sql.SQL("icrs.ra AS record_ra"),
                sql.SQL("icrs.dec AS record_dec"),
                sql.SQL("l2.ra AS candidate_ra"),
                sql.SQL("l2.dec AS candidate_dec"),
            ]
        )
        joins.append(sql.SQL("LEFT JOIN icrs.data icrs ON icrs.record_id = c.record_id"))
        joins.append(sql.SQL("LEFT JOIN layer2.objects l2 ON l2.pgc = c.pgc"))
    elif RuleDep.NATURE in deps or RuleDep.NAME in deps:
        joins.append(sql.SQL("LEFT JOIN layer2.objects l2 ON l2.pgc = c.pgc"))

    if RuleDep.NAME in deps:
        select_parts.append(
            sql.SQL(
                """
                (
                    named.design IS NOT NULL
                    AND (
                        EXISTS (
                            SELECT 1
                            FROM designation.data d2
                            JOIN layer0.records r2 ON r2.id = d2.record_id
                            WHERE d2.design = named.design AND r2.pgc = c.pgc
                        )
                        OR EXISTS (
                            SELECT 1 FROM layer2.objects l2n
                            WHERE l2n.name = named.design AND l2n.pgc = c.pgc
                        )
                    )
                ) AS same_name
                """
            )
        )
        joins.append(sql.SQL("LEFT JOIN designation.data named ON named.record_id = c.record_id"))

    if RuleDep.CLAIMED_PGC in deps:
        if pgc_column is None:
            raise ValueError("claimed_pgc column is required")
        select_parts.extend(
            [
                sql.SQL("raw.{col} AS claimed_pgc").format(col=sql.Identifier(pgc_column)),
                sql.SQL(
                    """
                    (
                        raw.{col} IS NOT NULL
                        AND EXISTS (SELECT 1 FROM layer2.objects l2c WHERE l2c.pgc = raw.{col})
                    ) AS claimed_pgc_exists
                    """
                ).format(col=sql.Identifier(pgc_column)),
            ]
        )
        joins.append(
            sql.SQL("JOIN {raw} raw ON raw.{id_col} = c.record_id").format(
                raw=sql.SQL("{}.{}").format(sql.Identifier("rawdata"), sql.Identifier(table_name)),
                id_col=sql.Identifier("hyperleda_internal_id"),
            )
        )

    if RuleDep.REDSHIFT in deps:
        select_parts.extend(
            [
                sql.SQL("z.cz AS record_cz"),
                sql.SQL("(SELECT l2_cz.cz FROM layer2.cz l2_cz WHERE l2_cz.pgc = c.pgc) AS candidate_cz"),
            ]
        )
        joins.append(sql.SQL("LEFT JOIN cz.data z ON z.record_id = c.record_id"))

    if RuleDep.NATURE in deps:
        select_parts.extend(
            [
                sql.SQL("n.type_name AS record_type"),
                sql.SQL("l2.objtype AS candidate_type"),
            ]
        )
        joins.append(sql.SQL("LEFT JOIN nature.data n ON n.record_id = c.record_id"))

    query = sql.SQL(
        """
        SELECT {selects}
        {joins}
        WHERE c.record_id = ANY(%s) AND c.pgc IS NOT NULL
        ORDER BY c.record_id, c.pgc
        """
    ).format(
        selects=sql.SQL(", ").join(select_parts),
        joins=sql.SQL("\n").join(joins),
    )
    rows = storage.query(query, params=[list(record_ids)])
    return _rows_to_batch(rows, deps)


def _rows_to_batch(rows: list[dict[str, Any]], deps: frozenset[RuleDep]) -> PairBatch:
    n = len(rows)
    record_ids = np.array([str(row["record_id"]) for row in rows], dtype=np.str_)
    candidate_pgcs = np.array([int(row["candidate_pgc"]) for row in rows], dtype=np.int64)

    distance_arcsec: NDArray[np.float64] | None = None
    if RuleDep.COORDINATES in deps:
        distance_arcsec = np.full(n, np.nan, dtype=np.float64)
        for i, row in enumerate(rows):
            record_ra, record_dec = row["record_ra"], row["record_dec"]
            candidate_ra, candidate_dec = row["candidate_ra"], row["candidate_dec"]
            if None in (record_ra, record_dec, candidate_ra, candidate_dec):
                continue
            distance_arcsec[i] = (
                angular_distance_deg(float(record_ra), float(record_dec), float(candidate_ra), float(candidate_dec))
                * 3600.0
            )

    same_name: NDArray[np.bool_] | None = None
    if RuleDep.NAME in deps:
        same_name = np.array([bool(row["same_name"]) for row in rows], dtype=np.bool_)

    claimed_pgc: NDArray[np.int64] | None = None
    claimed_pgc_exists: NDArray[np.bool_] | None = None
    if RuleDep.CLAIMED_PGC in deps:
        claimed_pgc = np.zeros(n, dtype=np.int64)
        claimed_pgc_exists = np.zeros(n, dtype=np.bool_)
        for i, row in enumerate(rows):
            claimed_pgc_exists[i] = bool(row["claimed_pgc_exists"])
            if row["claimed_pgc"] is not None:
                claimed_pgc[i] = int(row["claimed_pgc"])

    record_redshift: NDArray[np.float64] | None = None
    candidate_redshift: NDArray[np.float64] | None = None
    if RuleDep.REDSHIFT in deps:
        record_redshift = np.array([_cz_to_z(row["record_cz"]) for row in rows], dtype=np.float64)
        candidate_redshift = np.array([_cz_to_z(row["candidate_cz"]) for row in rows], dtype=np.float64)

    record_type: NDArray[np.str_] | None = None
    candidate_type: NDArray[np.str_] | None = None
    if RuleDep.NATURE in deps:
        record_type = np.array(
            ["" if row["record_type"] is None else str(row["record_type"]) for row in rows],
            dtype=np.str_,
        )
        candidate_type = np.array(
            ["" if row["candidate_type"] is None else str(row["candidate_type"]) for row in rows],
            dtype=np.str_,
        )

    return PairBatch(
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
