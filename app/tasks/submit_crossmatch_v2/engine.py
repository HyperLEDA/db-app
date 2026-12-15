import time
from collections.abc import Callable

import structlog

from app.specs import adminapi as spec
from app.tasks import repository
from app.tasks.submit_crossmatch_v2 import submit as crossmatch_submit_v2

ProgressCallback = Callable[[float, str], None]
SummaryCallback = Callable[[list[dict[str, object]], str], None]


def selection_for(request: spec.PreviewSubmitCrossmatchV2Request) -> crossmatch_submit_v2.SubmitV2Selection:
    return crossmatch_submit_v2.selection_from(
        table_name=request.table_name,
        accept_mode=request.accept_mode,
        rules_mode=request.rules_mode,
        rules=request.rules,
        row_filter=request.row_filter,
    )


def run(
    repo: repository.Repository,
    params: spec.SubmitCrossmatchV2Params,
    on_progress: ProgressCallback,
    on_summary: SummaryCallback,
    logger: structlog.stdlib.BoundLogger,
) -> None:
    selection = crossmatch_submit_v2.selection_from(
        table_name=params.table_name,
        accept_mode=params.accept_mode,
        rules_mode=params.rules_mode,
        rules=params.rules,
        row_filter=params.row_filter,
    )
    table_id, total_records = repo.submit_crossmatch_v2_table(selection)
    on_progress(0, f"Submitting crossmatch v2 for {params.table_name} ({total_records} records)")

    submitted = 0
    new_count = 0
    existing_count = 0
    processed = 0
    run_started = time.perf_counter()

    try:
        if total_records > 0:
            with repo.submit_crossmatch_v2_source(table_id, selection, total_records) as source:
                while fetched := source.fetch(params.batch_size):
                    batch_started = time.perf_counter()
                    record_ids, pair_batch = fetched
                    new_ids, existing_pairs = crossmatch_submit_v2.evaluate_batch(selection, record_ids, pair_batch)
                    batch_new, batch_existing = repo.write_submit_crossmatch_v2_batch(table_id, new_ids, existing_pairs)
                    submitted += batch_new + batch_existing
                    new_count += batch_new
                    existing_count += batch_existing
                    processed += len(record_ids)
                    elapsed_s = time.perf_counter() - run_started
                    eta_s = (
                        round(elapsed_s * (total_records - processed) / processed)
                        if 0 < processed < total_records
                        else 0
                    )
                    logger.info(
                        "Processed batch",
                        records_read=len(record_ids),
                        new=batch_new,
                        existing=batch_existing,
                        processed=processed,
                        total=total_records,
                        duration_ms=round((time.perf_counter() - batch_started) * 1000, 1),
                        eta_s=eta_s,
                    )
                    progress = min(100.0 * processed / total_records, 99.0)
                    on_progress(progress, f"Processed {processed} / {total_records} records ({submitted} submitted)")
    finally:
        on_summary(
            [
                {"outcome": "submitted", "count": submitted},
                {"outcome": "new", "count": new_count},
                {"outcome": "existing", "count": existing_count},
            ],
            f"Submitted {submitted}/{total_records} records",
        )
        on_progress(100, "Finished")
