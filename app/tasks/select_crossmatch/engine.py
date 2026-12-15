import time
from collections.abc import Callable
from typing import Any

import structlog

from app.lib.storage import sql_row_filter
from app.specs import adminapi as spec
from app.tasks import repository
from app.tasks.select_crossmatch.selection import select_inputs

ProgressCallback = Callable[[float, str], None]
DistributionCallback = Callable[[list[dict[str, Any]], str], None]


def run(
    repo: repository.Repository,
    params: spec.SelectCrossmatchParams,
    on_progress: ProgressCallback,
    on_distribution: DistributionCallback,
    logger: structlog.stdlib.BoundLogger,
) -> None:
    pgc_column = params.pgc_column.strip() or None
    radius_deg = params.radius_arcsec / 3600.0 if params.use_coordinates else max(params.radius_arcsec, 1.0) / 3600.0
    row_filter = sql_row_filter.row_filter_clause(params.row_filter)
    table_id, total_records = repo.crossmatch_table(params.table_name, row_filter)
    on_progress(0, f"Starting crossmatch selection for {params.table_name} ({total_records} records)")

    with_candidates = 0
    without_candidates = 0
    total = 0
    run_started = time.perf_counter()

    def emit_distribution(message: str) -> list[dict[str, Any]]:
        table = [
            {
                "bucket": "with_candidates",
                "count": with_candidates,
                "percent": round((100.0 * with_candidates / total) if total else 0.0, 1),
            },
            {
                "bucket": "without_candidates",
                "count": without_candidates,
                "percent": round((100.0 * without_candidates / total) if total else 0.0, 1),
            },
        ]
        on_distribution(table, message)
        return table

    try:
        with repo.select_crossmatch_source(
            table_id,
            params.table_name,
            row_filter,
            pgc_column,
            radius_deg,
            total_records,
            use_coordinates=params.use_coordinates,
            use_names=params.use_names,
        ) as source:
            while inputs := source.fetch(params.batch_size):
                batch_started = time.perf_counter()
                batch = select_inputs(
                    inputs,
                    use_coordinates=params.use_coordinates,
                    use_names=params.use_names,
                    pgc_column=pgc_column,
                    radius_deg=radius_deg,
                    layer2_pgcs=repo.layer2_pgcs,
                )
                for item in batch:
                    if item.candidates:
                        with_candidates += 1
                    else:
                        without_candidates += 1
                    total += 1
                if batch:
                    repo.set_crossmatch_candidates(table_id, [(item.record_id, item.candidates) for item in batch])
                elapsed_s = time.perf_counter() - run_started
                eta_s = round(elapsed_s * (total_records - total) / total) if 0 < total < total_records else 0
                table = emit_distribution(f"{total} records selected")
                logger.info(
                    "Processed batch",
                    records_read=len(inputs),
                    counts=[(row["bucket"], row["count"]) for row in table],
                    processed=total,
                    total=total_records,
                    duration_ms=round((time.perf_counter() - batch_started) * 1000, 1),
                    eta_s=eta_s,
                )
                progress = 100.0 if total_records == 0 else min(100.0, 100.0 * total / total_records)
                on_progress(min(progress, 99.0), f"Processed {total} / {total_records} records")
    finally:
        on_progress(100, "Finished")
