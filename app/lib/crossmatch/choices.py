from collections.abc import Sequence

from app.lib.storage import postgres

# crossmatch_choices only carries partial indexes on (pgc IS NOT NULL) and (pgc IS NULL).
_DELETE_NON_NULL = "DELETE FROM layer0.crossmatch_choices WHERE record_id = ANY(%s) AND pgc IS NOT NULL"
_DELETE_NULL = "DELETE FROM layer0.crossmatch_choices WHERE record_id = ANY(%s) AND pgc IS NULL"
_INSERT = """
    INSERT INTO layer0.crossmatch_choices (record_id, pgc)
    SELECT * FROM unnest(%s::bigint[], %s::integer[])
"""


def write_choice_rows(storage: postgres.PgStorage, rows: Sequence[tuple[int, Sequence[int]]]) -> None:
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
    storage.exec(_DELETE_NON_NULL, params=[record_ids])
    storage.exec(_DELETE_NULL, params=[record_ids])
    storage.exec(_INSERT, params=[insert_ids, insert_pgcs])
