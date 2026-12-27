import abc
import collections
import contextlib
import dataclasses
import math
import random
from collections.abc import Generator, Mapping, Sequence
from typing import LiteralString, override

import numpy as np
import numpy.typing as npt
import psycopg
from psycopg import rows as pg_rows
from psycopg import sql

from app.lib.storage import postgres, rawdata

# crossmatch_candidates only carries partial indexes on (pgc IS NOT NULL) and (pgc IS NULL).
_DELETE_IDS_NON_NULL = "DELETE FROM layer0.crossmatch_candidates WHERE record_id = ANY(%s) AND pgc IS NOT NULL"
_DELETE_IDS_NULL = "DELETE FROM layer0.crossmatch_candidates WHERE record_id = ANY(%s) AND pgc IS NULL"
_DELETE_RANGE_NON_NULL = (
    "DELETE FROM layer0.crossmatch_candidates WHERE record_id BETWEEN %s AND %s AND pgc IS NOT NULL"
)
_DELETE_RANGE_NULL = "DELETE FROM layer0.crossmatch_candidates WHERE record_id BETWEEN %s AND %s AND pgc IS NULL"
_INSERT_PAIRS = """
    INSERT INTO layer0.crossmatch_candidates (record_id, pgc)
    SELECT * FROM unnest(%s::bigint[], %s::integer[])
"""
_INSERT_NULLS = """
    INSERT INTO layer0.crossmatch_candidates (record_id, pgc)
    SELECT r, NULL FROM unnest(%s::bigint[]) AS u(r)
"""

# Above these record counts, parallel hash joins over sequential ranges beat per-record index seeks on HDD.
COORDINATES_ZONES_THRESHOLD = 100
NAMES_HASH_THRESHOLD = 10_000
ID_SCOPE_THRESHOLD = 50_000
_FETCH_CHUNK_SIZE = 250_000

PAIR_DTYPE = np.dtype([("record_id", np.int64), ("pgc", np.int32)])


@dataclasses.dataclass(frozen=True)
class SelectionScope:
    table_id: int
    table_name: str
    record_ids: npt.NDArray[np.int64] | None
    total_records: int
    min_id: int
    max_id: int

    def is_dense_range(self) -> bool:
        if self.total_records <= 0:
            return False
        return self.total_records * 2 >= (self.max_id - self.min_id + 1)

    def base_params(self) -> dict[str, object]:
        if self.record_ids is not None:
            return {"scope_ids": self.record_ids.tolist()}
        return {
            "table_id": self.table_id,
            "min_id": self.min_id,
            "max_id": self.max_id,
        }


class SearchChannel(abc.ABC):
    @property
    @abc.abstractmethod
    def name(self) -> str: ...

    @abc.abstractmethod
    def session_settings(self, scope: SelectionScope) -> Sequence[LiteralString]: ...

    @abc.abstractmethod
    def build_query(self, scope: SelectionScope) -> tuple[sql.Composed, dict[str, object]]: ...


@dataclasses.dataclass(frozen=True)
class PreviewCandidateDetail:
    pgc: int
    ra: float | None = None
    dec: float | None = None
    distance_deg: float | None = None
    design: str | None = None


@dataclasses.dataclass(frozen=True)
class PreviewSelectedRow:
    record_id: int
    designation: str | None
    ra: float | None
    dec: float | None
    candidates: list[PreviewCandidateDetail]


@dataclasses.dataclass(frozen=True)
class PreviewSelectionResult:
    sample_count: int
    candidate_counts: dict[int, int]
    rows: list[PreviewSelectedRow]


def spherical_distance_deg(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    d_dec = math.radians(dec1 - dec2)
    d_ra = math.radians(ra1 - ra2)
    a = (
        math.sin(d_dec * 0.5) ** 2
        + math.cos(math.radians(dec1)) * math.cos(math.radians(dec2)) * math.sin(d_ra * 0.5) ** 2
    )
    return 2.0 * math.degrees(math.asin(min(1.0, math.sqrt(a))))


def compute_zone_grid(radius_deg: float) -> tuple[float, int, list[int]]:
    # Floor the grid radius at 0.005 deg (18") so zone/cell counts stay <= 36k and pack into 32-bit int keys.
    eff_radius = max(min(radius_deg, 90.0), 0.005)
    zone_height = eff_radius * 2.002
    zmin = math.floor(-90.0 / zone_height) - 1
    zmax = math.floor(90.0 / zone_height) + 1
    sin_r = math.sin(math.radians(eff_radius))
    cells: list[int] = []
    for zone in range(zmin, zmax + 1):
        edge = max(abs(zone), abs(zone + 1)) * zone_height + zone_height
        if edge >= 90.0:
            cells.append(1)
            continue
        cos_edge = math.cos(math.radians(edge))
        if sin_r >= cos_edge:
            cells.append(1)
            continue
        half_width_deg = math.degrees(math.asin(sin_r / cos_edge))
        cells.append(max(1, math.floor(360.0 / (2.002 * half_width_deg))))
    return zone_height, zmin, cells


def _points_source_sql(scope: SelectionScope) -> sql.Composed:
    if scope.record_ids is not None:
        return sql.SQL(
            """
            SELECT sr.record_id, nc.ra, nc.dec
            FROM unnest(%(scope_ids)s::bigint[]) AS sr(record_id)
            JOIN icrs.data nc ON nc.record_id = sr.record_id
            WHERE nc.ra IS NOT NULL AND nc.dec IS NOT NULL AND nc.dec BETWEEN -90.0 AND 90.0
            """
        )
    if scope.is_dense_range():
        # Dense sequential ranges scan icrs.data directly (preserving exact row-count estimates so the planner hashes
        # layer2.objects instead of 80M+ probes); execute_channel filters hits against eligible_ids in memory.
        return sql.SQL(
            """
            SELECT nc.record_id, nc.ra, nc.dec
            FROM icrs.data nc
            WHERE nc.record_id BETWEEN %(min_id)s AND %(max_id)s
              AND nc.ra IS NOT NULL AND nc.dec IS NOT NULL AND nc.dec BETWEEN -90.0 AND 90.0
            """
        )
    return sql.SQL(
        """
        SELECT r.id AS record_id, nc.ra, nc.dec
        FROM layer0.records r
        JOIN icrs.data nc ON nc.record_id = r.id
        WHERE r.table_id = %(table_id)s AND r.pgc IS NULL
          AND nc.ra IS NOT NULL AND nc.dec IS NOT NULL AND nc.dec BETWEEN -90.0 AND 90.0
        """
    )


def _named_source_sql(scope: SelectionScope) -> sql.Composed:
    if scope.record_ids is not None:
        return sql.SQL(
            """
            SELECT d.record_id, d.design
            FROM unnest(%(scope_ids)s::bigint[]) AS sr(record_id)
            JOIN designation.data d ON d.record_id = sr.record_id
            """
        )
    if scope.is_dense_range():
        return sql.SQL(
            """
            SELECT d.record_id, d.design
            FROM designation.data d
            WHERE d.record_id BETWEEN %(min_id)s AND %(max_id)s
            """
        )
    return sql.SQL(
        """
        SELECT d.record_id, d.design
        FROM layer0.records r
        JOIN designation.data d ON d.record_id = r.id
        WHERE r.table_id = %(table_id)s AND r.pgc IS NULL
        """
    )


@dataclasses.dataclass(frozen=True)
class CoordinatesChannel(SearchChannel):
    radius_deg: float

    @property
    @override
    def name(self) -> str:
        return "coordinates"

    @override
    def session_settings(self, scope: SelectionScope) -> Sequence[LiteralString]:
        if scope.total_records <= COORDINATES_ZONES_THRESHOLD:
            return ()
        if scope.total_records <= ID_SCOPE_THRESHOLD:
            return ("SET LOCAL enable_mergejoin = off", "SET LOCAL work_mem = '64MB'")
        # Computed cell_key expressions get poor ndistinct estimates, so disable merge joins to force hash join.
        return (
            "SET LOCAL enable_mergejoin = off",
            "SET LOCAL max_parallel_workers_per_gather = 1",
            "SET LOCAL work_mem = '256MB'",
        )

    @override
    def build_query(self, scope: SelectionScope) -> tuple[sql.Composed, dict[str, object]]:
        points = _points_source_sql(scope)
        sin_half_r_sq = math.sin(math.radians(min(self.radius_deg, 180.0)) * 0.5) ** 2

        if scope.total_records <= COORDINATES_ZONES_THRESHOLD:
            gist_radius_deg = min(self.radius_deg * 1.001 + 1e-7, 180.0)
            query = sql.SQL(
                """
                SELECT p.record_id, l2.pgc
                FROM ({points}) p
                JOIN layer2.objects l2
                  ON l2.ra IS NOT NULL AND l2.dec IS NOT NULL AND l2.dec BETWEEN -90.0 AND 90.0
                 AND ST_DWithin(
                     ST_MakePoint(p.ra, p.dec)::geography,
                     ST_MakePoint(l2.ra, l2.dec)::geography,
                     RADIANS(%(gist_radius_deg)s) * 6371008.7714,
                     false
                 )
                 AND power(sin(radians(p.dec - l2.dec) * 0.5), 2)
                     + cos(radians(p.dec)) * cos(radians(l2.dec)) * power(sin(radians(p.ra - l2.ra) * 0.5), 2)
                     <= %(sin_half_r_sq)s
                """
            ).format(points=points)
            return query, {
                "gist_radius_deg": gist_radius_deg,
                "sin_half_r_sq": sin_half_r_sq,
            }

        zone_height, zmin, cells = compute_zone_grid(self.radius_deg)
        query = sql.SQL(
            """
            SELECT pr.record_id, c.pgc
            FROM (
                SELECT
                    p.record_id,
                    p.ra,
                    p.dec,
                    ((pz.zidx << 16) | (
                        ((floor(p.ra * pz.ncells / 360.0 - 0.5)::int + k.k) %% pz.ncells + pz.ncells) %% pz.ncells
                    )) AS cell_key
                FROM ({points}) p
                CROSS JOIN (VALUES (0), (1)) AS dz(dz)
                CROSS JOIN LATERAL (
                    SELECT
                        z.zidx,
                        (%(cells)s::int[])[z.zidx] AS ncells
                    FROM (SELECT (floor(p.dec / %(zone_height)s - 0.5)::int + dz.dz) - %(zmin)s + 1 AS zidx) z
                ) pz
                CROSS JOIN (VALUES (0), (1)) AS k(k)
            ) pr
            JOIN (
                SELECT
                    l2.pgc,
                    l2.ra,
                    l2.dec,
                    ((cz.zidx << 16) | (
                        ((floor(l2.ra * cz.ncells / 360.0)::int %% cz.ncells) + cz.ncells) %% cz.ncells
                    )) AS cell_key
                FROM layer2.objects l2
                CROSS JOIN LATERAL (
                    SELECT
                        z.zidx,
                        (%(cells)s::int[])[z.zidx] AS ncells
                    FROM (SELECT floor(l2.dec / %(zone_height)s)::int - %(zmin)s + 1 AS zidx) z
                ) cz
                WHERE l2.ra IS NOT NULL AND l2.dec IS NOT NULL AND l2.dec BETWEEN -90.0 AND 90.0
            ) c ON c.cell_key = pr.cell_key
            WHERE c.dec BETWEEN pr.dec - %(dec_pad)s AND pr.dec + %(dec_pad)s
              AND power(sin(radians(pr.dec - c.dec) * 0.5), 2)
                  + cos(radians(pr.dec)) * cos(radians(c.dec)) * power(sin(radians(pr.ra - c.ra) * 0.5), 2)
                  <= %(sin_half_r_sq)s
            """
        ).format(points=points)
        return query, {
            "zone_height": zone_height,
            "zmin": zmin,
            "cells": cells,
            "dec_pad": self.radius_deg * 1.001,
            "sin_half_r_sq": sin_half_r_sq,
        }


@dataclasses.dataclass(frozen=True)
class NamesChannel(SearchChannel):
    @property
    @override
    def name(self) -> str:
        return "names"

    @override
    def session_settings(self, scope: SelectionScope) -> Sequence[LiteralString]:
        if scope.total_records <= NAMES_HASH_THRESHOLD:
            return ()
        return (
            "SET LOCAL enable_mergejoin = off",
            "SET LOCAL max_parallel_workers_per_gather = 1",
            "SET LOCAL work_mem = '256MB'",
        )

    @override
    def build_query(self, scope: SelectionScope) -> tuple[sql.Composed, dict[str, object]]:
        named = _named_source_sql(scope)
        if scope.total_records <= NAMES_HASH_THRESHOLD:
            # Ordering distinct designations sweeps data_design_idx forward instead of random B-tree seeks on HDD;
            # sole_record_id skips probing layer0.records for unsubmitted self-matches.
            query = sql.SQL(
                """
                WITH named AS MATERIALIZED (
                    {named}
                ),
                unique_designs AS MATERIALIZED (
                    SELECT
                        design,
                        CASE WHEN min(record_id) = max(record_id) THEN min(record_id) END AS sole_record_id
                    FROM named
                    GROUP BY design
                    ORDER BY design
                )
                SELECT n.record_id, x.pgc
                FROM named n
                JOIN (
                    SELECT u.design, r.pgc
                    FROM unique_designs u
                    JOIN designation.data d
                      ON d.design = u.design
                     AND (u.sole_record_id IS NULL OR d.record_id <> u.sole_record_id)
                    JOIN layer0.records r ON r.id = d.record_id AND r.pgc IS NOT NULL
                    UNION ALL
                    SELECT u.design, l2.pgc
                    FROM unique_designs u
                    JOIN layer2.objects l2 ON l2.name = u.design
                ) x ON x.design = n.design
                """
            ).format(named=named)
            return query, {}

        query = sql.SQL(
            """
            SELECT n.record_id, x.pgc
            FROM ({named}) n
            JOIN (
                SELECT d.design, r.pgc
                FROM designation.data d
                JOIN layer0.records r ON r.id = d.record_id
                WHERE r.pgc IS NOT NULL
                UNION ALL
                SELECT l2.name AS design, l2.pgc
                FROM layer2.objects l2
                WHERE l2.name IS NOT NULL
            ) x ON x.design = n.design
            """
        ).format(named=named)
        return query, {}


@dataclasses.dataclass(frozen=True)
class ClaimedPgcChannel(SearchChannel):
    pgc_column: str

    @property
    @override
    def name(self) -> str:
        return "claimed_pgc"

    @override
    def session_settings(self, scope: SelectionScope) -> Sequence[LiteralString]:
        if scope.record_ids is not None:
            return ()
        return ("SET LOCAL max_parallel_workers_per_gather = 1", "SET LOCAL work_mem = '128MB'")

    @override
    def build_query(self, scope: SelectionScope) -> tuple[sql.Composed, dict[str, object]]:
        raw_table = sql.SQL("{}.{}").format(
            sql.Identifier(rawdata.RAWDATA_SCHEMA),
            sql.Identifier(scope.table_name),
        )
        id_col = sql.Identifier(rawdata.INTERNAL_ID_COLUMN_NAME)
        pgc_col = sql.Identifier(self.pgc_column)

        if scope.record_ids is not None:
            query = sql.SQL(
                """
                SELECT sr.record_id, l2.pgc
                FROM unnest(%(scope_ids)s::bigint[]) AS sr(record_id)
                JOIN {raw} raw ON raw.{id_col} = sr.record_id
                JOIN layer2.objects l2 ON l2.pgc = raw.{pgc_col}::bigint
                WHERE raw.{pgc_col} IS NOT NULL
                """
            ).format(raw=raw_table, id_col=id_col, pgc_col=pgc_col)
            return query, {}

        query = sql.SQL(
            """
            SELECT raw.{id_col} AS record_id, l2.pgc
            FROM {raw} raw
            JOIN layer2.objects l2 ON l2.pgc = raw.{pgc_col}::bigint
            WHERE raw.{id_col} BETWEEN %(min_id)s AND %(max_id)s
              AND raw.{pgc_col} IS NOT NULL
            """
        ).format(raw=raw_table, id_col=id_col, pgc_col=pgc_col)
        return query, {}


def build_channels(
    *,
    use_coordinates: bool,
    radius_deg: float,
    use_names: bool,
    pgc_column: str | None,
) -> list[SearchChannel]:
    channels: list[SearchChannel] = []
    if use_coordinates:
        channels.append(CoordinatesChannel(radius_deg=radius_deg))
    if use_names:
        channels.append(NamesChannel())
    if pgc_column is not None:
        channels.append(ClaimedPgcChannel(pgc_column=pgc_column))
    return channels


def scope_for_records(
    table_id: int,
    table_name: str,
    eligible_ids: npt.NDArray[np.int64],
) -> SelectionScope:
    total = int(len(eligible_ids))
    if total == 0:
        return SelectionScope(
            table_id=table_id,
            table_name=table_name,
            record_ids=eligible_ids,
            total_records=0,
            min_id=0,
            max_id=0,
        )
    min_id = int(eligible_ids[0])
    max_id = int(eligible_ids[-1])
    ids = eligible_ids if total <= ID_SCOPE_THRESHOLD else None
    return SelectionScope(
        table_id=table_id,
        table_name=table_name,
        record_ids=ids,
        total_records=total,
        min_id=min_id,
        max_id=max_id,
    )


@contextlib.contextmanager
def _readonly_cursor(
    storage: postgres.PgStorage,
    settings: Sequence[LiteralString] = (),
) -> Generator[psycopg.Cursor[tuple[object, ...]]]:
    thread_conn = storage.get_thread_conn()
    if thread_conn is not None:
        yield from _enter_readonly_tx(thread_conn, settings)
        return
    with storage.get_pool().connection() as pooled_conn:
        yield from _enter_readonly_tx(pooled_conn, settings)


def _enter_readonly_tx(
    conn: psycopg.Connection,
    settings: Sequence[LiteralString],
) -> Generator[psycopg.Cursor[tuple[object, ...]]]:
    is_top_level = conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    with conn.transaction():
        if is_top_level:
            conn.execute("SET LOCAL TRANSACTION READ ONLY")
        conn.execute("SET LOCAL jit = off")
        # Parallel Hash allocates in /dev/shm (capped at container shm_size) instead of spilling to disk; use heap Hash.
        conn.execute("SET LOCAL enable_parallel_hash = off")
        # RA > 180 deg is valid ICRS but causes PostGIS geography casts on the small-scope path to emit notices.
        conn.execute("SET LOCAL client_min_messages = warning")
        for stmt in settings:
            conn.execute(stmt)
        with conn.cursor(row_factory=pg_rows.tuple_row) as cur:
            yield cur


def load_eligible_record_ids(
    storage: postgres.PgStorage,
    table_id: int,
    table_name: str,
    row_filter: sql.Composable | None,
) -> npt.NDArray[np.int64]:
    if row_filter is None:
        query: sql.Composable = sql.SQL(
            "SELECT id FROM layer0.records WHERE table_id = %(table_id)s AND pgc IS NULL ORDER BY id"
        )
    else:
        raw_table = sql.SQL("{}.{}").format(
            sql.Identifier(rawdata.RAWDATA_SCHEMA),
            sql.Identifier(table_name),
        )
        id_col = sql.Identifier(rawdata.INTERNAL_ID_COLUMN_NAME)
        query = sql.SQL(
            """
            SELECT rec.id
            FROM layer0.records rec
            JOIN {raw} raw ON raw.{id_col} = rec.id
            WHERE rec.table_id = %(table_id)s AND rec.pgc IS NULL AND ({row_filter})
            ORDER BY rec.id
            """
        ).format(raw=raw_table, id_col=id_col, row_filter=row_filter)

    chunks: list[npt.NDArray[np.int64]] = []
    with _readonly_cursor(storage) as cur:
        cur.execute(query, {"table_id": table_id}, binary=True)
        while rows := cur.fetchmany(_FETCH_CHUNK_SIZE):
            chunks.append(np.fromiter((int(r[0]) for r in rows), dtype=np.int64, count=len(rows)))
    if not chunks:
        return np.empty(0, dtype=np.int64)
    return chunks[0] if len(chunks) == 1 else np.concatenate(chunks)


def filter_pairs_to_ids(
    pairs: npt.NDArray[np.void],
    sorted_ids: npt.NDArray[np.int64],
) -> npt.NDArray[np.void]:
    if len(pairs) == 0:
        return pairs
    if len(sorted_ids) == 0:
        return np.empty(0, dtype=PAIR_DTYPE)
    rids = pairs["record_id"]
    idx = np.searchsorted(sorted_ids, rids)
    safe_idx = np.minimum(idx, len(sorted_ids) - 1)
    keep = (idx < len(sorted_ids)) & (sorted_ids[safe_idx] == rids)
    return pairs[keep]


def execute_channel(
    storage: postgres.PgStorage,
    channel: SearchChannel,
    scope: SelectionScope,
    eligible_ids: npt.NDArray[np.int64] | None = None,
) -> npt.NDArray[np.void]:
    if scope.total_records == 0:
        return np.empty(0, dtype=PAIR_DTYPE)
    query, channel_params = channel.build_query(scope)
    params: dict[str, object] = {**scope.base_params(), **channel_params}

    chunks: list[npt.NDArray[np.void]] = []
    with _readonly_cursor(storage, channel.session_settings(scope)) as cur:
        cur.execute(query, params, binary=True)
        while rows := cur.fetchmany(_FETCH_CHUNK_SIZE):
            chunks.append(np.array(rows, dtype=PAIR_DTYPE))
    pairs = np.empty(0, dtype=PAIR_DTYPE) if not chunks else (chunks[0] if len(chunks) == 1 else np.concatenate(chunks))
    if scope.record_ids is None and eligible_ids is not None:
        return filter_pairs_to_ids(pairs, eligible_ids)
    return pairs


def merge_channel_pairs(
    channel_outputs: Sequence[npt.NDArray[np.void]],
) -> tuple[npt.NDArray[np.int64], npt.NDArray[np.int32]]:
    non_empty = [arr for arr in channel_outputs if len(arr) > 0]
    if not non_empty:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int32)
    combined = non_empty[0].copy() if len(non_empty) == 1 else np.concatenate(non_empty)
    combined.sort(order=["record_id", "pgc"])
    rids: npt.NDArray[np.int64] = combined["record_id"]
    pgcs: npt.NDArray[np.int32] = combined["pgc"]
    keep = np.ones(len(combined), dtype=np.bool_)
    keep[1:] = (rids[1:] != rids[:-1]) | (pgcs[1:] != pgcs[:-1])
    return np.ascontiguousarray(rids[keep]), np.ascontiguousarray(pgcs[keep])


def write_selection_batch(
    storage: postgres.PgStorage,
    batch_ids: npt.NDArray[np.int64],
    hit_rids: npt.NDArray[np.int64],
    hit_pgcs: npt.NDArray[np.int32],
) -> tuple[int, int]:
    if len(batch_ids) == 0:
        return 0, 0
    min_rid = int(batch_ids[0])
    max_rid = int(batch_ids[-1])
    lo = int(np.searchsorted(hit_rids, min_rid, side="left"))
    hi = int(np.searchsorted(hit_rids, max_rid, side="right"))
    b_hit_rids = hit_rids[lo:hi]
    b_hit_pgcs = hit_pgcs[lo:hi]

    if len(b_hit_rids) > 0:
        idx = np.searchsorted(b_hit_rids, batch_ids)
        safe_idx = np.minimum(idx, len(b_hit_rids) - 1)
        has_hit = (idx < len(b_hit_rids)) & (b_hit_rids[safe_idx] == batch_ids)
    else:
        has_hit = np.zeros(len(batch_ids), dtype=np.bool_)

    null_rids = batch_ids[~has_hit]
    with_candidates = int(has_hit.sum())
    without_candidates = int(len(null_rids))

    # Execute directly on the cursor so PgStorage.exec debug logging does not serialize 50k-element ID arrays.
    with storage.get_connection().cursor() as cur:
        cur.execute("SET LOCAL synchronous_commit = off")
        # Unfiltered sequential batches are contiguous ranges, letting DELETE scan each partial index in one range pass.
        if max_rid - min_rid + 1 == len(batch_ids):
            cur.execute(_DELETE_RANGE_NON_NULL, [min_rid, max_rid], binary=True)
            cur.execute(_DELETE_RANGE_NULL, [min_rid, max_rid], binary=True)
        else:
            id_list = batch_ids.tolist()
            cur.execute(_DELETE_IDS_NON_NULL, [id_list], binary=True)
            cur.execute(_DELETE_IDS_NULL, [id_list], binary=True)

        if len(b_hit_rids) > 0:
            cur.execute(_INSERT_PAIRS, [b_hit_rids.tolist(), b_hit_pgcs.tolist()], binary=True)
        if len(null_rids) > 0:
            cur.execute(_INSERT_NULLS, [null_rids.tolist()], binary=True)

    return with_candidates, without_candidates


def preview_selection(
    storage: postgres.PgStorage,
    table_id: int,
    table_name: str,
    record_ids: Sequence[int],
    channels: Sequence[SearchChannel],
    *,
    row_limit: int,
) -> PreviewSelectionResult:
    if not record_ids:
        return PreviewSelectionResult(sample_count=0, candidate_counts={}, rows=[])

    sorted_ids = np.array(sorted(set(record_ids)), dtype=np.int64)
    scope = scope_for_records(table_id, table_name, sorted_ids)
    channel_outputs = [execute_channel(storage, ch, scope, sorted_ids) for ch in channels]
    hit_rids, hit_pgcs = merge_channel_pairs(channel_outputs)

    cand_counts = np.searchsorted(hit_rids, sorted_ids, side="right") - np.searchsorted(
        hit_rids, sorted_ids, side="left"
    )
    histogram: collections.Counter[int] = collections.Counter(int(c) for c in cand_counts.tolist())

    if len(sorted_ids) > row_limit:
        display_ids = sorted(random.sample(sorted_ids.tolist(), row_limit))
    else:
        display_ids = sorted_ids.tolist()

    display_cands: dict[int, list[int]] = {}
    all_pgcs: set[int] = set()
    for rid in display_ids:
        lo = int(np.searchsorted(hit_rids, rid, side="left"))
        hi = int(np.searchsorted(hit_rids, rid, side="right"))
        pgcs = [int(p) for p in hit_pgcs[lo:hi].tolist()]
        display_cands[rid] = pgcs
        all_pgcs.update(pgcs)

    rec_coords, rec_designs = _load_display_records(storage, display_ids)
    obj_details = _load_display_objects(storage, sorted(all_pgcs))

    rows: list[PreviewSelectedRow] = []
    for rid in display_ids:
        rec_coord = rec_coords.get(rid)
        rec_ra = rec_coord[0] if rec_coord is not None else None
        rec_dec = rec_coord[1] if rec_coord is not None else None
        candidates: list[PreviewCandidateDetail] = []
        for pgc in display_cands[rid]:
            obj = obj_details.get(pgc)
            if obj is None:
                candidates.append(PreviewCandidateDetail(pgc=pgc))
                continue
            cand_ra, cand_dec, cand_name = obj
            dist_deg: float | None = None
            if rec_ra is not None and rec_dec is not None and cand_ra is not None and cand_dec is not None:
                dist_deg = spherical_distance_deg(rec_ra, rec_dec, cand_ra, cand_dec)
            candidates.append(
                PreviewCandidateDetail(
                    pgc=pgc,
                    ra=cand_ra,
                    dec=cand_dec,
                    distance_deg=dist_deg,
                    design=cand_name,
                )
            )
        rows.append(
            PreviewSelectedRow(
                record_id=rid,
                designation=rec_designs.get(rid),
                ra=rec_ra,
                dec=rec_dec,
                candidates=candidates,
            )
        )

    return PreviewSelectionResult(
        sample_count=int(len(sorted_ids)),
        candidate_counts=dict(sorted(histogram.items())),
        rows=rows,
    )


def _load_display_records(
    storage: postgres.PgStorage,
    record_ids: Sequence[int],
) -> tuple[dict[int, tuple[float | None, float | None]], dict[int, str]]:
    if not record_ids:
        return {}, {}
    ids = list(record_ids)
    coord_rows = storage.query(
        "SELECT record_id, ra, dec FROM icrs.data WHERE record_id = ANY(%s)",
        params=[ids],
        read_only=True,
    )
    coords: dict[int, tuple[float | None, float | None]] = {
        int(r["record_id"]): (
            float(r["ra"]) if r["ra"] is not None else None,
            float(r["dec"]) if r["dec"] is not None else None,
        )
        for r in coord_rows
    }
    design_rows = storage.query(
        "SELECT record_id, min(design) AS design FROM designation.data WHERE record_id = ANY(%s) GROUP BY record_id",
        params=[ids],
        read_only=True,
    )
    designs: dict[int, str] = {int(r["record_id"]): str(r["design"]) for r in design_rows if r["design"] is not None}
    return coords, designs


def _load_display_objects(
    storage: postgres.PgStorage,
    pgcs: Sequence[int],
) -> Mapping[int, tuple[float | None, float | None, str | None]]:
    if not pgcs:
        return {}
    rows = storage.query(
        "SELECT pgc, ra, dec, name FROM layer2.objects WHERE pgc = ANY(%s)",
        params=[list(pgcs)],
        read_only=True,
    )
    return {
        int(r["pgc"]): (
            float(r["ra"]) if r["ra"] is not None else None,
            float(r["dec"]) if r["dec"] is not None else None,
            str(r["name"]) if r["name"] is not None else None,
        )
        for r in rows
    }


def write_candidate_rows(storage: postgres.PgStorage, rows: Sequence[tuple[int, Sequence[int]]]) -> None:
    if not rows:
        return
    latest = {record_id: list(pgcs) for record_id, pgcs in rows}
    record_ids = list(latest)
    insert_ids: list[int] = []
    insert_pgcs: list[int | None] = []
    for record_id, pgcs in latest.items():
        if not pgcs:
            insert_ids.append(record_id)
            insert_pgcs.append(None)
            continue
        for pgc in pgcs:
            insert_ids.append(record_id)
            insert_pgcs.append(pgc)
    storage.exec(_DELETE_IDS_NON_NULL, params=[record_ids])
    storage.exec(_DELETE_IDS_NULL, params=[record_ids])
    storage.exec(_INSERT_PAIRS, params=[insert_ids, insert_pgcs])


__all__ = [
    "COORDINATES_ZONES_THRESHOLD",
    "ID_SCOPE_THRESHOLD",
    "NAMES_HASH_THRESHOLD",
    "PAIR_DTYPE",
    "ClaimedPgcChannel",
    "CoordinatesChannel",
    "NamesChannel",
    "PreviewCandidateDetail",
    "PreviewSelectedRow",
    "PreviewSelectionResult",
    "SearchChannel",
    "SelectionScope",
    "build_channels",
    "compute_zone_grid",
    "execute_channel",
    "filter_pairs_to_ids",
    "load_eligible_record_ids",
    "merge_channel_pairs",
    "preview_selection",
    "scope_for_records",
    "spherical_distance_deg",
    "write_candidate_rows",
    "write_selection_batch",
]
