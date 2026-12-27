import json
from collections.abc import Sequence
from typing import Any

from app.lib.crossmatch.models import ParameterMatches
from app.lib.crossmatch.parameters import parameters_payload
from app.lib.storage import enums, postgres

_UPSERT = """
    INSERT INTO layer0.crossmatch (record_id, triage_status, metadata)
    SELECT * FROM unnest(%s::bigint[], %s::layer0.triage_status[], %s::json[]) ORDER BY 1
    ON CONFLICT (record_id) DO UPDATE SET triage_status = EXCLUDED.triage_status, metadata = EXCLUDED.metadata
"""


def candidates_to_metadata(candidates: Sequence[int | tuple[int, ParameterMatches]]) -> dict[str, Any]:
    if not candidates:
        return {}
    stored: list[dict[str, Any]] = []
    for candidate in candidates:
        if isinstance(candidate, int):
            stored.append({"pgc": candidate})
            continue
        pgc, matches = candidate
        stored.append({"pgc": pgc, "parameters": parameters_payload(matches)})
    return {"candidates": stored}


def write_crossmatch_rows(
    storage: postgres.PgStorage,
    rows: Sequence[tuple[int, enums.RecordTriageStatus, Sequence[int | tuple[int, ParameterMatches]]]],
) -> None:
    # A single INSERT cannot touch the same row twice, so keep the last write per record like row-by-row upserts did.
    latest = {rid: (triage, cands) for rid, triage, cands in rows}
    storage.exec(
        _UPSERT,
        params=[
            list(latest),
            [triage.value for triage, _ in latest.values()],
            [json.dumps(candidates_to_metadata(cands)) for _, cands in latest.values()],
        ],
    )


def layer2_pgcs(storage: postgres.PgStorage, pgcs: list[int], *, read_only: bool = False) -> set[int]:
    if not pgcs:
        return set()
    return {
        int(row["pgc"])
        for row in storage.query(
            "SELECT pgc FROM layer2.objects WHERE pgc = ANY(%s)", params=[pgcs], read_only=read_only
        )
    }
