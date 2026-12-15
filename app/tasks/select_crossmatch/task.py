import random
from collections import Counter
from collections.abc import Mapping
from typing import Any

import structlog

from app.catalogs import layer0
from app.lib.storage import sql_row_filter
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository
from app.tasks.select_crossmatch import engine
from app.tasks.select_crossmatch.selection import SelectedRecord, select_inputs

_PREVIEW_V2_ROW_LIMIT = 20


def _preview_v2_row(item: SelectedRecord) -> spec.PreviewSelectCrossmatchRow:
    neighbor_by_pgc = {n.pgc: n for n in item.neighbors}
    candidates: list[spec.PreviewSelectCrossmatchCandidate] = []
    for pgc in item.candidates:
        neighbor = neighbor_by_pgc.get(pgc)
        if neighbor is None:
            candidates.append(spec.PreviewSelectCrossmatchCandidate(pgc=pgc))
            continue
        candidates.append(
            spec.PreviewSelectCrossmatchCandidate(
                pgc=pgc,
                ra=neighbor.ra,
                dec=neighbor.dec,
                distance_arcsec=round(neighbor.distance_deg * 3600, 2),
                design=neighbor.design,
            )
        )
    return spec.PreviewSelectCrossmatchRow(
        record_id=item.record_id,
        designation=item.designation,
        ra=item.ra,
        dec=item.dec,
        candidates=candidates,
    )


def _candidate_count_stats(selected: list[SelectedRecord]) -> list[spec.PreviewSelectCrossmatchCandidateCountStat]:
    total = len(selected)
    counts = Counter(len(item.candidates) for item in selected)
    return [
        spec.PreviewSelectCrossmatchCandidateCountStat(
            candidate_count=candidate_count,
            percent=round((100.0 * count / total) if total else 0.0, 1),
        )
        for candidate_count, count in sorted(counts.items())
    ]


class SelectCrossmatchTask(layer2_common.Layer2StorageTask):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        params: Mapping[str, Any] | None = None,
        *,
        repo: repository.Repository | None = None,
    ) -> None:
        super().__init__(logger, repo=repo)
        self._params = dict(params or {})

    @classmethod
    def name(cls) -> str:
        return "select-crossmatch"

    def preview(self, request: spec.PreviewSelectCrossmatchRequest) -> spec.PreviewSelectCrossmatchResponse:
        pgc_column = request.pgc_column.strip() or None
        if pgc_column is not None:
            info = self.repository.get_table_metadata(layer0.RAWDATA_SCHEMA, request.table_name)
            if not info.columns:
                raise NotFoundError(entity_name="table", entity=request.table_name)
            if pgc_column not in info.columns:
                raise RuleValidationError(f"column {pgc_column} not found in {request.table_name}")
        row_filter = sql_row_filter.row_filter_clause(request.row_filter)
        try:
            record_ids, eligible, total = self.repository.sample_crossmatch_records(
                request.table_name, request.sample_size, row_filter
            )
        except RuntimeError as exc:
            if "not in layer0.tables" not in str(exc):
                raise
            raise NotFoundError(entity_name="table", entity=request.table_name) from exc

        radius_deg = (
            request.radius_arcsec / 3600.0 if request.use_coordinates else max(request.radius_arcsec, 1.0) / 3600.0
        )
        inputs = self.repository.fetch_select_crossmatch_inputs(
            request.table_name,
            record_ids,
            pgc_column,
            radius_deg,
            use_coordinates=request.use_coordinates,
            use_names=request.use_names,
        )
        selected = select_inputs(
            inputs,
            use_coordinates=request.use_coordinates,
            use_names=request.use_names,
            pgc_column=pgc_column,
            radius_deg=radius_deg,
            layer2_pgcs=self.repository.layer2_pgcs,
        )
        return spec.PreviewSelectCrossmatchResponse(
            total_count=total,
            eligible_count=eligible,
            sample_count=len(selected),
            candidate_count_stats=_candidate_count_stats(selected),
            rows=[
                _preview_v2_row(item)
                for item in (
                    random.sample(selected, _PREVIEW_V2_ROW_LIMIT)
                    if len(selected) > _PREVIEW_V2_ROW_LIMIT
                    else selected
                )
            ],
        )

    def run(self) -> None:
        params = spec.SelectCrossmatchParams.model_validate(self._params)
        progress = artifacts.ProgressTracker("select-crossmatch-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_distribution(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("select-crossmatch-distribution", rows, description)

        engine.run(self.repository, params, on_progress, on_distribution, self.log)
