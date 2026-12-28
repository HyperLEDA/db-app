from collections.abc import Sequence
from typing import Any

from psycopg import sql

from app.adminapi import model
from app.catalogs.layer0 import rawdata_table, require_table_id, touch_pgcs
from app.lib.crossmatch import choices as crossmatch_choices
from app.lib.crossmatch import data as crossmatch_data
from app.lib.crossmatch import query as crossmatch_query
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.crossmatch import submit as crossmatch_submit
from app.lib.crossmatch import submit_manual as crossmatch_submit_manual
from app.lib.crossmatch import submit_v2 as crossmatch_submit_v2
from app.lib.crossmatch.query import filtered_record_count, filtered_record_sample, filtered_tablesample
from app.lib.storage import enums, postgres

_TABLESAMPLE_MIN_ROWS_PER_LIMIT = 100
_TABLESAMPLE_OVERSAMPLING = 3
_TABLESAMPLE_RETRY_FACTOR = 4
_TABLESAMPLE_MIN_SCANNED = 200
_TABLESAMPLE_RATE_START_PERCENT = 1.0


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


class Layer0RecordRepository(postgres.TransactionalPGRepository):
    def register_records(self, table_name: str, record_ids: Sequence[int]) -> None:
        if len(record_ids) == 0:
            raise RuntimeError("no records to upsert")

        table_id = require_table_id(self._storage, table_name)
        with self._storage.get_connection().cursor() as cur:
            cur.execute("CREATE TEMP TABLE records_staging (id bigint, table_id int) ON COMMIT DROP")
            type_rows = self._storage.query(
                "SELECT a.attname, a.atttypid FROM pg_attribute a "
                "WHERE a.attrelid = 'records_staging'::regclass AND a.attnum > 0 AND NOT a.attisdropped"
            )
            column_types = {row["attname"]: row["atttypid"] for row in type_rows}
            with cur.copy("COPY records_staging (id, table_id) FROM STDIN (FORMAT BINARY)") as copy:
                copy.set_types([column_types["id"], column_types["table_id"]])
                for record_id in record_ids:
                    copy.write_row((record_id, table_id))
            cur.execute(
                """
                INSERT INTO layer0.records (id, table_id)
                SELECT id, table_id FROM records_staging
                ORDER BY id
                ON CONFLICT (id) DO NOTHING
                """
            )

    def set_crossmatch_results(self, rows: list[tuple[int, enums.RecordTriageStatus, list[int]]]) -> None:
        if not rows:
            return
        with self.with_tx():
            with rawdata_table(self._storage, record_ids=[record_id for record_id, _, _ in rows]):
                choice_rows = [(record_id, candidates) for record_id, _, candidates in rows]
                crossmatch_data.write_crossmatch_rows(self._storage, rows)
                crossmatch_selection.write_candidate_rows(self._storage, choice_rows)
                crossmatch_choices.write_choice_rows(self._storage, choice_rows)

    def assign_record_pgcs(self, record_ids: Sequence[int]) -> None:
        if not record_ids:
            return
        with self.with_tx():
            crossmatch_submit.assign_record_pgcs(self._storage, record_ids)

    def preview_submit_crossmatch(
        self, selection: crossmatch_submit.SubmitSelection, sample_size: int
    ) -> list[dict[str, Any]]:
        table_id = require_table_id(self._storage, selection.table_name)
        rows = self._storage.query(crossmatch_submit.sample_query(selection), params=[table_id, sample_size])
        return crossmatch_submit.preview_rows(list(rows))

    def estimate_submit_eligible_percent(self, selection: crossmatch_submit.SubmitSelection) -> float:
        table_id = require_table_id(self._storage, selection.table_name)
        query = crossmatch_submit.estimate_eligible_rate_query(selection)
        percent = _TABLESAMPLE_RATE_START_PERCENT
        while True:
            row = self._storage.query(query, params=[percent, table_id], read_only=True)[0]
            scanned = int(row["scanned"])
            passing = int(row["passing"])
            if scanned >= _TABLESAMPLE_MIN_SCANNED or percent >= 100.0:
                if scanned == 0:
                    return 0.0
                return round(100.0 * passing / scanned, 1)
            percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

    def preview_submit_crossmatch_v2(
        self, selection: crossmatch_submit_v2.SubmitV2Selection, sample_size: int
    ) -> tuple[list[crossmatch_submit_v2.SubmitV2Decision], float, int]:
        table_id = require_table_id(self._storage, selection.table_name)
        return crossmatch_submit_v2.preview_decisions(self._storage, table_id, selection, sample_size)

    def preview_submit_crossmatch_v2_rows(
        self, decisions: list[crossmatch_submit_v2.SubmitV2Decision]
    ) -> list[dict[str, Any]]:
        return crossmatch_submit_v2.preview_rows(self._storage, decisions)

    def preview_submit_crossmatch_manual(
        self, selection: crossmatch_submit_manual.SubmitManualSelection, sample_size: int
    ) -> tuple[list[crossmatch_submit_manual.SubmitManualDecision], int]:
        table_id = require_table_id(self._storage, selection.table_name)
        return crossmatch_submit_manual.preview_decisions(self._storage, table_id, selection, sample_size)

    def preview_submit_crossmatch_manual_rows(
        self, decisions: list[crossmatch_submit_manual.SubmitManualDecision]
    ) -> list[dict[str, Any]]:
        return crossmatch_submit_manual.preview_rows(self._storage, decisions)

    def upsert_pgc(self, pgcs: dict[int, int | None]) -> None:
        pgcs_to_insert = {record_id: pgc for record_id, pgc in pgcs.items() if pgc is not None}
        new_records = [record_id for record_id, pgc in pgcs.items() if pgc is None]
        if new_records:
            shared_pgc = self._mint_pgc_ids(1)[0]
            for record_id in new_records:
                pgcs_to_insert[record_id] = shared_pgc
        if not pgcs_to_insert:
            return
        with rawdata_table(self._storage, record_ids=list(pgcs_to_insert.keys())):
            previous_pgcs = {
                int(row["pgc"])
                for row in self._storage.query(
                    "SELECT pgc FROM layer0.records WHERE id = ANY(%s) AND pgc IS NOT NULL",
                    params=[list(pgcs_to_insert.keys())],
                )
            }
            self._storage.execute_batch(
                "UPDATE layer0.records SET pgc = v.pgc FROM (VALUES (%s, %s)) AS v(record_id, pgc) "
                "WHERE layer0.records.id = v.record_id",
                [[record_id, pgc_id] for record_id, pgc_id in pgcs_to_insert.items()],
            )
            touch_pgcs(self._storage, list(previous_pgcs | set(pgcs_to_insert.values())))

    def _mint_pgc_ids(self, count: int) -> list[int]:
        rows = self._storage.query(
            f"""INSERT INTO common.pgc (id)
            VALUES {",".join(["(DEFAULT)"] * count)}
            RETURNING id"""
        )
        return [int(row["id"]) for row in rows]

    def merge_pgcs(self, merges: list[tuple[int, list[int]]]) -> int:
        if not merges:
            return 0

        source_pgcs: list[int] = []
        target_pgcs: list[int] = []
        touched_pgcs: list[int] = []
        for target_pgc, sources in merges:
            touched_pgcs.append(target_pgc)
            for source_pgc in sources:
                source_pgcs.append(source_pgc)
                target_pgcs.append(target_pgc)
                touched_pgcs.append(source_pgc)

        rows = self._storage.query(
            """
            UPDATE layer0.records AS r
            SET pgc = v.target_pgc
            FROM unnest(%s::int[], %s::int[]) AS v(source_pgc, target_pgc)
            WHERE r.pgc = v.source_pgc
            RETURNING r.id
            """,
            params=[source_pgcs, target_pgcs],
        )
        with rawdata_table(self._storage, record_ids=[int(row["id"]) for row in rows]):
            touch_pgcs(self._storage, touched_pgcs)
        return len(rows)

    def sample_crossmatch_records(
        self,
        table_name: str,
        limit: int,
        row_filter: sql.Composable | None = None,
    ) -> tuple[list[int], int, int]:
        table_id = require_table_id(self._storage, table_name)
        counts = self._storage.query_one(
            """
            SELECT
                (SELECT COUNT(*)::int FROM layer0.records WHERE table_id = %s) AS total,
                (SELECT COUNT(*)::int FROM layer0.records WHERE table_id = %s AND pgc IS NULL) AS eligible
            """,
            params=[table_id, table_id],
        )
        total, eligible = int(counts["total"]), int(counts["eligible"])
        if total == 0 or eligible == 0:
            return [], 0, total

        if row_filter is None:
            if eligible < _TABLESAMPLE_MIN_ROWS_PER_LIMIT * limit:
                rows = self._storage.query(
                    "SELECT id FROM layer0.records WHERE table_id = %s AND pgc IS NULL ORDER BY random() LIMIT %s",
                    params=[table_id, limit],
                    read_only=True,
                )
                return [int(row["id"]) for row in rows], eligible, total

            percent = min(100.0, 100.0 * _TABLESAMPLE_OVERSAMPLING * limit / eligible)
            query = """
                SELECT id FROM layer0.records TABLESAMPLE SYSTEM (%s)
                WHERE table_id = %s AND pgc IS NULL
                ORDER BY random()
                LIMIT %s
            """
            while True:
                rows = self._storage.query(query, params=[percent, table_id, limit], read_only=True)
                if len(rows) >= limit or percent >= 100.0:
                    return [int(row["id"]) for row in rows], eligible, total
                percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

        unsubmitted = sql.SQL("({}) AND rec.pgc IS NULL").format(row_filter)
        if total < _TABLESAMPLE_MIN_ROWS_PER_LIMIT * limit:
            eligible = int(
                self._storage.query_one(filtered_record_count(table_name, unsubmitted), params=[table_id])["cnt"]
            )
            if eligible == 0:
                return [], 0, total
            rows = self._storage.query(
                filtered_record_sample(table_name, unsubmitted),
                params=[table_id, limit],
                read_only=True,
            )
            return [int(row["id"]) for row in rows], eligible, total

        # The eligible count is estimated from the sample: an exact filtered count scans the whole table.
        percent = min(100.0, 100.0 * _TABLESAMPLE_OVERSAMPLING * limit / total)
        query = filtered_tablesample(table_name, row_filter)
        while True:
            row = self._storage.query(query, params=[percent, limit], read_only=True)[0]
            scanned, passing = int(row["scanned"]), int(row["passing"])
            if passing >= limit or percent >= 100.0:
                eligible = passing if percent >= 100.0 else round(total * passing / max(scanned, 1))
                return [int(record_id) for record_id in row["ids"]], eligible, total
            percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

    def fetch_crossmatch_inputs(
        self,
        table_name: str,
        record_ids: Sequence[int],
        pgc_column: str | None,
        radius_deg: float,
        *,
        include_redshift: bool,
        include_nature: bool,
    ) -> list[dict[str, Any]]:
        if not record_ids:
            return []
        bulk = len(record_ids) > crossmatch_query.BULK_THRESHOLD
        query = crossmatch_query.crossmatch_input(
            crossmatch_query.id_records(table_name, pgc_column),
            include_redshift=include_redshift,
            include_nature=include_nature,
            bulk=bulk,
        )
        return self._fetch_crossmatch_inputs(query, list(record_ids), radius_deg)

    def preview_select_crossmatch(
        self,
        table_name: str,
        record_ids: Sequence[int],
        channels: Sequence[crossmatch_selection.SearchChannel],
        *,
        row_limit: int,
    ) -> crossmatch_selection.PreviewSelectionResult:
        if not record_ids:
            return crossmatch_selection.PreviewSelectionResult(sample_count=0, candidate_counts={}, rows=[])
        table_id = require_table_id(self._storage, table_name)
        return crossmatch_selection.preview_selection(
            self._storage,
            table_id,
            table_name,
            record_ids,
            channels,
            row_limit=row_limit,
        )

    def _fetch_crossmatch_inputs(
        self, query: sql.Composable, record_ids: list[int], radius_deg: float
    ) -> list[dict[str, Any]]:
        with self.with_tx():
            self._storage.exec("SET TRANSACTION READ ONLY")
            self._storage.exec("SET LOCAL jit = off")
            # RA above 180 deg is valid but makes PostGIS emit a NOTICE per row when casting to geography.
            self._storage.exec("SET LOCAL client_min_messages = warning")
            with self._storage.get_connection().cursor() as cursor:
                cursor.execute(query, {"ids": record_ids, "radius": radius_deg})
                return cursor.fetchall()

    def layer2_pgcs(self, pgcs: list[int]) -> set[int]:
        return crossmatch_data.layer2_pgcs(self._storage, pgcs, read_only=True)

    def get_layer2_objects(self, pgcs: Sequence[int]) -> dict[int, model.Layer2Object]:
        if not pgcs:
            return {}
        rows = self._storage.query(
            """
            SELECT
                o.pgc,
                o.name,
                o.objtype,
                o.ra,
                o.e_ra,
                o.dec,
                o.e_dec,
                c.cz,
                c.e_cz
            FROM layer2.objects AS o
            LEFT JOIN layer2.cz AS c ON c.pgc = o.pgc
            WHERE o.pgc = ANY(%s)
            """,
            params=[list(pgcs)],
            read_only=True,
        )
        return {
            int(row["pgc"]): model.Layer2Object(
                pgc=int(row["pgc"]),
                name=None if row["name"] is None else str(row["name"]),
                type_name=None if row["objtype"] is None else str(row["objtype"]),
                ra=_optional_float(row["ra"]),
                e_ra=_optional_float(row["e_ra"]),
                dec=_optional_float(row["dec"]),
                e_dec=_optional_float(row["e_dec"]),
                cz=_optional_float(row["cz"]),
                e_cz=_optional_float(row["e_cz"]),
            )
            for row in rows
        }
