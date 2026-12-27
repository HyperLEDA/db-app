import time
from collections.abc import Callable

import structlog

from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.storage import sql_row_filter
from app.specs import adminapi as spec
from app.tasks import repository

ProgressCallback = Callable[[float, str], None]
DistributionCallback = Callable[[list[dict[str, object]], str], None]

# Cap write transactions + Prefect artifact round-trips on 10M+ tables when UI sends small default batch_size.
_MAX_WRITE_BATCHES = 400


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
    channels = crossmatch_selection.build_channels(
        use_coordinates=params.use_coordinates,
        radius_deg=radius_deg,
        use_names=params.use_names,
        pgc_column=pgc_column,
    )

    table_id, eligible_ids = repo.select_crossmatch_records(params.table_name, row_filter)
    total_records = int(len(eligible_ids))
    on_progress(0, f"Starting crossmatch selection for {params.table_name} ({total_records} records)")

    with_candidates = 0
    without_candidates = 0
    total = 0

    def emit_distribution(message: str) -> list[dict[str, object]]:
        table: list[dict[str, object]] = [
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
        if total_records > 0:
            scope = crossmatch_selection.scope_for_records(table_id, params.table_name, eligible_ids)
            channel_outputs = []
            for idx, channel in enumerate(channels):
                progress_pct = 50.0 * idx / max(len(channels), 1)
                on_progress(progress_pct, f"Running {channel.name} search ({total_records} records)")
                channel_outputs.append(repo.run_select_crossmatch_channel(channel, scope, eligible_ids))

            hit_rids, hit_pgcs = crossmatch_selection.merge_channel_pairs(channel_outputs)
            write_step = max(params.batch_size, (total_records + _MAX_WRITE_BATCHES - 1) // _MAX_WRITE_BATCHES)
            write_started = time.perf_counter()

            for start in range(0, total_records, write_step):
                batch_started = time.perf_counter()
                batch_ids = eligible_ids[start : start + write_step]
                batch_with, batch_without = repo.write_select_crossmatch_batch(batch_ids, hit_rids, hit_pgcs)
                with_candidates += batch_with
                without_candidates += batch_without
                total += int(len(batch_ids))

                elapsed_s = time.perf_counter() - write_started
                eta_s = round(elapsed_s * (total_records - total) / total) if 0 < total < total_records else 0
                table = emit_distribution(f"{total} records selected")
                logger.info(
                    "Processed batch",
                    records_read=int(len(batch_ids)),
                    counts=[(row["bucket"], row["count"]) for row in table],
                    processed=total,
                    total=total_records,
                    duration_ms=round((time.perf_counter() - batch_started) * 1000, 1),
                    eta_s=eta_s,
                )
                progress = 50.0 + 49.0 * total / total_records
                on_progress(min(progress, 99.0), f"Processed {total} / {total_records} records")

            repo.touch_crossmatch_table(table_id)
    finally:
        on_progress(100, "Finished")
