from app.catalogs.layer0 import rawdata_table, touch_pgcs
from app.lib.crossmatch import choices as crossmatch_choices
from app.lib.crossmatch import data as crossmatch_data
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.crossmatch import submit as crossmatch_submit
from app.lib.storage import enums, postgres


class Layer0RecordRepository(postgres.TransactionalPGRepository):
    def register_records(self, table_name: str, record_ids: list[str]) -> None:
        if len(record_ids) == 0:
            raise RuntimeError("no records to upsert")

        with rawdata_table(self._storage, table_name=table_name) as table_ids:
            table_id = table_ids[0]
            with self._storage.get_connection().cursor() as cur:
                cur.execute("CREATE TEMP TABLE records_staging (id text, table_id int) ON COMMIT DROP")
                with cur.copy("COPY records_staging (id, table_id) FROM STDIN") as copy:
                    for record_id in record_ids:
                        copy.write_row((record_id, table_id))
                cur.execute(
                    """
                    INSERT INTO layer0.records (id, table_id)
                    SELECT id, table_id FROM records_staging
                    ON CONFLICT (id) DO UPDATE SET table_id = EXCLUDED.table_id
                    """
                )

    def set_crossmatch_results(self, rows: list[tuple[str, enums.RecordTriageStatus, list[int]]]) -> None:
        if not rows:
            return
        with self.with_tx():
            with rawdata_table(self._storage, record_ids=[record_id for record_id, _, _ in rows]):
                choice_rows = [(record_id, candidates) for record_id, _, candidates in rows]
                crossmatch_data.write_crossmatch_rows(self._storage, rows)
                crossmatch_selection.write_candidate_rows(self._storage, choice_rows)
                crossmatch_choices.write_choice_rows(self._storage, choice_rows)

    def assign_record_pgcs(self, record_ids: list[str]) -> None:
        if not record_ids:
            return
        with self.with_tx():
            crossmatch_submit.assign_record_pgcs(self._storage, record_ids)

    def upsert_pgc(self, pgcs: dict[str, int | None]) -> None:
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
        with rawdata_table(self._storage, record_ids=[row["id"] for row in rows]):
            touch_pgcs(self._storage, touched_pgcs)
        return len(rows)
