import random
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

import structlog

from app.catalogs import layer0
from app.lib.crossmatch.models import MatchedRecord
from app.lib.crossmatch.parameters import parameters_payload
from app.lib.crossmatch.resolver import Resolver
from app.lib.storage import sql_row_filter
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository
from app.tasks.crossmatch import engine
from app.tasks.crossmatch.matching import (
    candidate_pgcs,
    distribution_key,
    ordered_distribution_keys,
    resolve_inputs,
    results_to_rows,
)

_PREVIEW_RETURN_SIZE = 10


def _preview_row(item: MatchedRecord, candidates: list[int]) -> spec.PreviewCrossmatchRow:
    return spec.PreviewCrossmatchRow(
        record_id=item.record_id,
        parameters=spec.PreviewCrossmatchParameters.model_validate(parameters_payload(item.result.parameters)),
        candidates=candidates,
        designation=item.designation,
        ra=item.ra,
        dec=item.dec,
        neighbors=[
            spec.PreviewCrossmatchNeighbor(
                pgc=n.pgc, ra=n.ra, dec=n.dec, distance_arcsec=round(n.distance_deg * 3600, 2), design=n.design
            )
            for n in item.neighbors
        ],
    )


def _statistics(matched: list[MatchedRecord], written: dict[str, list[int]]) -> list[spec.PreviewCrossmatchStat]:
    grouped: dict[tuple, list[MatchedRecord]] = defaultdict(list)
    for item in matched:
        grouped[distribution_key(item.result)].append(item)
    counts = {key: len(items) for key, items in grouped.items()}
    total = len(matched)
    return [
        spec.PreviewCrossmatchStat(
            status=status.value,
            triage=triage.value,
            parameters=spec.PreviewCrossmatchParameters.model_validate(parameters_payload(dict(parameter_items))),
            count=len(items),
            percent=round((100.0 * len(items) / total) if total else 0.0, 1),
            rows=[
                _preview_row(item, written.get(item.record_id, []))
                for item in (random.sample(items, _PREVIEW_RETURN_SIZE) if len(items) > _PREVIEW_RETURN_SIZE else items)
            ],
        )
        for status, triage, parameter_items in ordered_distribution_keys(counts)
        if (items := grouped[(status, triage, parameter_items)])
    ]


class CrossmatchTask(layer2_common.Layer2StorageTask):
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
        return "crossmatch"

    def preview(self, request: spec.PreviewCrossmatchRequest) -> spec.PreviewCrossmatchResponse:
        include_redshift = request.include_redshift
        pgc_column = request.pgc_column.strip()
        include_pgc = bool(pgc_column)
        if include_pgc:
            info = self.repository.get_table_metadata(layer0.RAWDATA_SCHEMA, request.table_name)
            if not info.columns:
                raise NotFoundError(entity_name="table", entity=request.table_name)
            if pgc_column not in info.columns:
                raise RuleValidationError(f"column {pgc_column} not found in {request.table_name}")
        if include_redshift and not (request.redshift_tolerance > 0):
            raise RuleValidationError("redshift_tolerance must be greater than 0 when include_redshift is true")
        row_filter = sql_row_filter.row_filter_clause(request.row_filter)
        try:
            record_ids, eligible, total = self.repository.sample_crossmatch_records(
                request.table_name, request.sample_size, row_filter
            )
        except RuntimeError as exc:
            if "not in layer0.tables" not in str(exc):
                raise
            raise NotFoundError(entity_name="table", entity=request.table_name) from exc

        resolver = Resolver(
            radius_deg=request.radius_arcsec / 3600.0,
            pgc_column=pgc_column or None,
            redshift_tolerance=request.redshift_tolerance if include_redshift else None,
            include_pgc=include_pgc,
            include_redshift=include_redshift,
            include_nature=request.include_nature,
        )
        inputs = self.repository.fetch_crossmatch_inputs(
            request.table_name,
            record_ids,
            resolver.pgc_column,
            resolver.search_radius_deg,
            include_redshift=include_redshift,
            include_nature=request.include_nature,
        )
        matched = resolve_inputs(inputs, resolver, self.repository.layer2_pgcs)
        written = {
            record_id: candidate_pgcs(candidates)
            for record_id, _, candidates in results_to_rows([(item.record_id, item.result) for item in matched])
        }
        return spec.PreviewCrossmatchResponse(
            total_count=total,
            eligible_count=eligible,
            sample_count=len(matched),
            statistics=_statistics(matched, written),
        )

    def run(self) -> None:
        params = spec.CrossmatchParams.model_validate(self._params)
        progress = artifacts.ProgressTracker("crossmatch-progress")

        def on_progress(value: float, description: str) -> None:
            progress.update(value, description)

        def on_distribution(rows: list[dict[str, Any]], description: str) -> None:
            artifacts.emit_table("crossmatch-distribution", rows, description)

        engine.run(self.repository, params, on_progress, on_distribution, self.log)
