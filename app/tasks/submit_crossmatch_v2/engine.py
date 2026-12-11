import time
from collections.abc import Callable
from typing import Any

import structlog

from app.lib.crossmatch import submit_v2 as crossmatch_submit_v2
from app.specs import adminapi as spec
from app.tasks import repository

ProgressCallback = Callable[[float, str], None]
SummaryCallback = Callable[[list[dict[str, Any]], str], None]


def run(
    repo: repository.Repository,
    params: spec.SubmitCrossmatchV2Params,
    on_progress: ProgressCallback,
    on_summary: SummaryCallback,
    logger: structlog.stdlib.BoundLogger,
) -> None:
    selection = crossmatch_submit_v2.selection_from(
        table_name=params.table_name,
        include_manual=params.include_manual,
        accept_mode=params.accept_mode,
        rules_mode=params.rules_mode,
        rules=params.rules,
        row_filter=params.row_filter,
    )
    on_progress(0, f"Planning submission for {params.table_name}")
    submitted = 0
    new_count = 0
    existing_count = 0
    manual_count = 0
    eligible = 0
    try:
        plan_started = time.perf_counter()
        with repo.submit_crossmatch_v2_plan(selection, params.batch_size) as (table_id, eligible):
            logger.info(
                "Planned submission",
                total=eligible,
                duration_ms=round((time.perf_counter() - plan_started) * 1000, 1),
            )
            on_progress(0, f"Submitting crossmatch v2 for {params.table_name} ({eligible} records)")
            run_started = time.perf_counter()
            for start in range(0, eligible, params.batch_size):
                stop = min(start + params.batch_size, eligible)
                batch_started = time.perf_counter()
                batch_new, batch_existing, batch_manual = repo.submit_crossmatch_v2_batch(table_id, start, stop)
                submitted += batch_new + batch_existing + batch_manual
                new_count += batch_new
                existing_count += batch_existing
                manual_count += batch_manual
                elapsed_s = time.perf_counter() - run_started
                eta_s = round(elapsed_s * (eligible - stop) / stop) if stop < eligible else 0
                logger.info(
                    "Processed batch",
                    records_read=stop - start,
                    new=batch_new,
                    existing=batch_existing,
                    manual=batch_manual,
                    processed=stop,
                    total=eligible,
                    duration_ms=round((time.perf_counter() - batch_started) * 1000, 1),
                    eta_s=eta_s,
                )
                on_progress(min(100.0 * stop / eligible, 99.0), f"Submitted {submitted} / {eligible} records")
    finally:
        on_summary(
            [
                {"outcome": "submitted", "count": submitted},
                {"outcome": "new", "count": new_count},
                {"outcome": "existing", "count": existing_count},
                {"outcome": "manual", "count": manual_count},
            ],
            f"Submitted {submitted}/{eligible} records",
        )
        on_progress(100, "Finished")
