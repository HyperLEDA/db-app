from collections.abc import Sequence

from app.lib.storage import postgres

_DELETE = "DELETE FROM layer0.crossmatch_candidates WHERE record_id = ANY(%s)"
_INSERT = """
    INSERT INTO layer0.crossmatch_candidates (record_id, pgc)
    SELECT * FROM unnest(%s::text[], %s::integer[])
"""


def write_candidate_rows(storage: postgres.PgStorage, rows: Sequence[tuple[str, Sequence[int]]]) -> None:
    if not rows:
        return
    latest = {record_id: list(pgcs) for record_id, pgcs in rows}
    record_ids = list(latest)
    insert_ids: list[str] = []
    insert_pgcs: list[int | None] = []
    for record_id, pgcs in latest.items():
        if not pgcs:
            insert_ids.append(record_id)
            insert_pgcs.append(None)
            continue
        for pgc in pgcs:
            insert_ids.append(record_id)
            insert_pgcs.append(pgc)
    storage.exec(_DELETE, params=[record_ids])
    storage.exec(_INSERT, params=[insert_ids, insert_pgcs])
