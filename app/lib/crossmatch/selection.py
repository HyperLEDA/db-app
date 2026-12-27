from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.lib.crossmatch.matching import angular_distance_deg
from app.lib.crossmatch.models import Neighbor
from app.lib.storage import postgres

_DELETE = "DELETE FROM layer0.crossmatch_candidates WHERE record_id = ANY(%s)"
_INSERT = """
    INSERT INTO layer0.crossmatch_candidates (record_id, pgc)
    SELECT * FROM unnest(%s::bigint[], %s::integer[])
"""


@dataclass(frozen=True)
class SelectedRecord:
    record_id: int
    candidates: list[int]
    designation: str | None
    ra: float | None
    dec: float | None
    neighbors: list[Neighbor]


def select_inputs(
    inputs: Sequence[Mapping[str, Any]],
    *,
    use_coordinates: bool,
    use_names: bool,
    pgc_column: str | None,
    radius_deg: float,
    layer2_pgcs: Callable[[list[int]], set[int]],
) -> list[SelectedRecord]:
    record_pgc_by_id = (
        {int(row["id"]): int(row["claimed_pgc"]) if row["claimed_pgc"] is not None else None for row in inputs}
        if pgc_column is not None
        else {}
    )
    claimed = {pgc for pgc in record_pgc_by_id.values() if pgc is not None}
    existing_pgcs = layer2_pgcs(list(claimed)) if claimed else set()

    same_name_pgcs_by_record: dict[int, set[int]] = defaultdict(set)
    if use_names:
        for row in inputs:
            for pgc in row["same_name_pgcs"] or []:
                same_name_pgcs_by_record[int(row["id"])].add(int(pgc))

    by_record: dict[int, Mapping[str, Any]] = {}
    for row in inputs:
        by_record[int(row["id"])] = row

    selected: list[SelectedRecord] = []
    for record_id, row in by_record.items():
        new_ra, new_dec = row["ra"], row["dec"]
        neighbors: list[Neighbor] = []
        candidates: set[int] = set()

        if use_coordinates and new_ra is not None and new_dec is not None and row["neighbor_pgcs"]:
            for pgc, existing_ra, existing_dec, design in zip(
                row["neighbor_pgcs"],
                row["neighbor_ras"],
                row["neighbor_decs"],
                row["neighbor_designs"],
                strict=True,
            ):
                dist = angular_distance_deg(float(new_ra), float(new_dec), float(existing_ra), float(existing_dec))
                if dist <= radius_deg:
                    neighbors.append(
                        Neighbor(
                            pgc=int(pgc),
                            ra=float(existing_ra),
                            dec=float(existing_dec),
                            distance_deg=dist,
                            design=design,
                        )
                    )
                    candidates.add(int(pgc))

        if use_names:
            candidates.update(same_name_pgcs_by_record.get(record_id, ()))

        record_pgc = record_pgc_by_id.get(record_id)
        if pgc_column is not None and record_pgc is not None and record_pgc in existing_pgcs:
            candidates.add(record_pgc)

        selected.append(
            SelectedRecord(
                record_id=record_id,
                candidates=sorted(candidates),
                designation=row["design"],
                ra=float(new_ra) if new_ra is not None else None,
                dec=float(new_dec) if new_dec is not None else None,
                neighbors=neighbors,
            )
        )
    return selected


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
    storage.exec(_DELETE, params=[record_ids])
    storage.exec(_INSERT, params=[insert_ids, insert_pgcs])
