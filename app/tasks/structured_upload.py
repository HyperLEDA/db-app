import time
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import psycopg
import pydantic
import structlog

from app.catalogs import layer0, layer1
from app.lib import formula
from app.lib.storage import sql_row_filter
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec
from app.tasks import artifacts, layer2_common, repository

_RESERVED_PARAMETERS = frozenset({"table_name", "batch_size", "row_filter"})
_SKIP_FOREIGN_KEYS_MIN_ROWS = 100_000


def build_catalog_schema(repo: repository.Repository, catalog: layer1.Catalog) -> spec.CatalogSchema:
    object_cls = layer1.get_catalog_object_type(catalog)
    schema_name, table_name = object_cls.layer1_table().split(".", maxsplit=1)
    table_info = repo.get_table_metadata(schema_name, table_name)
    return spec.CatalogSchema(
        catalog=catalog.value,
        title=object_cls.title(),
        description=object_cls.description(),
        fields=[spec.field_from_column(col) for col in layer1.writable_columns(table_info)],
    )


def build_catalog_schemas(repo: repository.Repository) -> list[spec.CatalogSchema]:
    return [build_catalog_schema(repo, catalog) for catalog in layer1.Catalog]


def build_catalog_params_model(schema: spec.CatalogSchema) -> type[pydantic.BaseModel]:
    field_defs: dict[str, Any] = {
        "table_name": (str, pydantic.Field(min_length=1, description="Raw data table name")),
    }
    for field in schema.fields:
        if field.name in _RESERVED_PARAMETERS or not field.name.isidentifier():
            raise RuntimeError(f"catalog column {field.name!r} cannot be a task parameter")
        description = _field_description(field)
        if field.required:
            field_defs[field.name] = (formula.ExpressionStr, pydantic.Field(description=description))
        else:
            field_defs[field.name] = (formula.ExpressionStr, pydantic.Field(default="", description=description))
    field_defs["batch_size"] = (
        int,
        pydantic.Field(default=10_000, ge=1, le=500_000, description="Rows read per batch"),
    )
    field_defs["row_filter"] = (
        str,
        pydantic.Field(default="", description="SQL boolean appended to the rawdata query"),
    )
    model_name = "".join(part.capitalize() for part in schema.catalog.split("_")) + "UploadParams"
    return pydantic.create_model(model_name, **field_defs)


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, np.generic):
        return value.item()
    return str(value)


def _foreign_key_field(exc: psycopg.errors.ForeignKeyViolation) -> str:
    detail = getattr(getattr(exc, "diag", None), "message_detail", None) or ""
    if detail.startswith("Key (") and ")=" in detail:
        return detail[len("Key (") : detail.index(")=")].split(",")[0].strip()
    return ""


def _evaluate_field(
    field: formula.OutputField,
    source: str,
    expression: formula.Expression,
    columns: Mapping[str, formula.Value],
    column_units: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    ids: Sequence[str],
) -> tuple[list[Any], spec.PreviewFieldError | None]:
    try:
        return formula.evaluate_field(field, source, expression, columns, column_units, rows, ids), None
    except RuntimeError as batch_error:
        error = spec.PreviewFieldError(field=field.name, message=str(batch_error))

    for row, record_id in zip(rows, ids, strict=True):
        row_columns = {
            column: formula.column_quantity([row[column]], column_units.get(column, ""))
            for column in expression.referenced_columns
        }
        try:
            formula.evaluate_field(field, source, expression, row_columns, column_units, [row], [record_id])
        except RuntimeError as row_error:
            return [], spec.PreviewFieldError(field=field.name, message=str(row_error), record_id=record_id)
    return [], error


class StructuredCatalogUploadTask(layer2_common.Layer2StorageTask):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        catalog: layer1.Catalog | None = None,
        params: Mapping[str, Any] | None = None,
        *,
        repo: repository.Repository | None = None,
    ) -> None:
        super().__init__(logger, repo=repo)
        self._catalog = catalog
        self._params = dict(params or {})

    @classmethod
    def name(cls) -> str:
        return "structured-catalog-upload"

    def preview(self, request: spec.PreviewStructuredUploadRequest) -> spec.PreviewStructuredUploadResponse:
        try:
            catalog = layer1.Catalog(request.catalog)
        except ValueError as exc:
            raise NotFoundError(entity_name="catalog", entity=request.catalog) from exc

        object_cls = layer1.get_catalog_object_type(catalog)
        schema_name, layer1_table = object_cls.layer1_table().split(".", maxsplit=1)
        layer1_info = self.repository.get_table_metadata(schema_name, layer1_table)
        fields_by_name = {}
        for col in layer1.writable_columns(layer1_info):
            field = spec.field_from_column(col)
            fields_by_name[field.name] = formula.OutputField(field.name, field.data_type.value, field.unit)

        expressions = {name: source.strip() for name, source in request.expressions.items() if source.strip()}
        unknown = sorted(set(expressions) - set(fields_by_name))
        if unknown:
            raise RuleValidationError(f"unknown fields for catalog {catalog.value}: {', '.join(unknown)}")

        raw_info = self.repository.get_table_metadata(layer0.RAWDATA_SCHEMA, request.table_name)
        if not raw_info.columns:
            raise NotFoundError(entity_name="table", entity=request.table_name)
        column_units = {name: col.unit for name, col in raw_info.columns.items() if col.unit}

        errors: list[spec.PreviewFieldError] = []
        parsed: dict[str, formula.Expression] = {}
        for name, source in expressions.items():
            try:
                expression = formula.parse(source)
            except formula.ExpressionError as e:
                errors.append(spec.PreviewFieldError(field=name, message=str(e)))
                continue
            missing = sorted(expression.referenced_columns - set(raw_info.columns))
            if missing:
                errors.append(
                    spec.PreviewFieldError(
                        field=name, message=f"columns not found in {request.table_name}: {', '.join(missing)}"
                    )
                )
                continue
            parsed[name] = expression

        referenced = sorted(set().union(*(expr.referenced_columns for expr in parsed.values())))
        fetch_columns = [name for name in referenced if name != layer0.INTERNAL_ID_COLUMN_NAME]
        row_filter = sql_row_filter.row_filter_clause(request.row_filter)
        eligible_count, total_count = self.repository.count_rawdata_eligible(request.table_name, row_filter)
        rows = self.repository.sample_rawdata(request.table_name, fetch_columns, request.limit, row_filter)

        kept, ids, columns = formula.prepare_batch(rows, referenced, column_units, layer0.INTERNAL_ID_COLUMN_NAME)
        outputs: dict[str, list[Any]] = {}
        if kept:
            for name, expression in parsed.items():
                result, error = _evaluate_field(
                    fields_by_name[name], expressions[name], expression, columns, column_units, kept, ids
                )
                if error is not None:
                    errors.append(error)
                else:
                    outputs[name] = result

        kept_index = {id(row): index for index, row in enumerate(kept)}
        preview_rows: list[spec.PreviewRow] = []
        for row in rows:
            index = kept_index.get(id(row))
            skipped_reason = None
            if index is None:
                nulls = [column for column in referenced if row.get(column) is None]
                skipped_reason = f"null in {', '.join(nulls)}"
            preview_rows.append(
                spec.PreviewRow(
                    record_id=str(row[layer0.INTERNAL_ID_COLUMN_NAME]),
                    inputs={column: _json_value(row.get(column)) for column in referenced},
                    outputs={}
                    if index is None
                    else {name: _json_value(values[index]) for name, values in outputs.items()},
                    skipped_reason=skipped_reason,
                )
            )

        required_fields = [col.name for col in layer1.writable_columns(layer1_info) if col.not_null]
        if not errors and ids and outputs and all(name in outputs for name in required_fields):
            output_columns = list(outputs.keys())
            data = [[outputs[name][i] for name in output_columns] for i in range(len(ids))]
            try:
                self.repository.probe_structured_insert(
                    object_cls.layer1_table(),
                    output_columns,
                    list(ids),
                    data,
                    conflict_keys=object_cls.layer1_primary_keys(),
                )
            except psycopg.errors.ForeignKeyViolation as e:
                errors.append(
                    spec.PreviewFieldError(
                        field=_foreign_key_field(e),
                        message=layer1.format_foreign_key_violation(e),
                    )
                )

        return spec.PreviewStructuredUploadResponse(
            rows=preview_rows,
            errors=errors,
            eligible_count=eligible_count,
            total_count=total_count,
        )

    def run(self) -> None:
        catalog = self._catalog
        if catalog is None:
            raise RuntimeError("catalog is required to run structured upload")
        schema = build_catalog_schema(self.repository, catalog)
        form = build_catalog_params_model(schema).model_validate(self._params)
        values = form.model_dump()
        expressions = _selected_expressions(schema, values)
        parsed = {name: formula.parse(source) for name, source in expressions.items()}
        needed = set().union(*(expr.referenced_columns for expr in parsed.values()))
        table_name = str(values["table_name"])
        raw_info = self.repository.get_table_metadata(layer0.RAWDATA_SCHEMA, table_name)
        _require_columns(table_name, needed, set(raw_info.columns))
        column_units = {name: col.unit for name, col in raw_info.columns.items() if col.unit}
        output_columns = [field.name for field in schema.fields if field.name in expressions]
        fields_by_name = {
            field.name: formula.OutputField(field.name, field.data_type.value, field.unit) for field in schema.fields
        }
        row_filter = sql_row_filter.row_filter_clause(str(values["row_filter"]))
        progress = artifacts.ProgressTracker("structured-upload-progress")
        progress.update(0, "Reading raw data")
        if row_filter is None:
            total = self.repository.get_table_record_count(table_name)
        else:
            total = self.repository.count_rawdata(table_name, row_filter)
        if total == 0:
            progress.update(100, "Finished")
            return
        processed = 0
        rows_written_total = 0
        skip_foreign_keys = total > _SKIP_FOREIGN_KEYS_MIN_ROWS
        fetch_columns = [name for name in sorted(needed) if name != layer0.INTERNAL_ID_COLUMN_NAME]
        run_started = time.perf_counter()

        def consume(rows: list[dict[str, Any]], *, done: int, span: int, **log_fields: Any) -> None:
            nonlocal processed, rows_written_total
            batch_started = time.perf_counter()
            processed += len(rows)
            ids, data = formula.evaluate_batch(
                rows,
                output_columns,
                expressions,
                parsed,
                fields_by_name,
                column_units,
                layer0.INTERNAL_ID_COLUMN_NAME,
            )
            rows_kept = len(ids)
            rows_written = 0
            if ids:
                self.repository.save_structured_data(
                    catalog,
                    output_columns,
                    ids,
                    data,
                    skip_foreign_keys=skip_foreign_keys,
                )
                rows_written = rows_kept
                rows_written_total += rows_written
            elapsed_s = time.perf_counter() - run_started
            eta_s = round(elapsed_s * (span - done) / done) if 0 < done < span else 0
            self.log.info(
                "Processed batch",
                rows_read=len(rows),
                rows_kept=rows_kept,
                rows_dropped=len(rows) - rows_kept,
                rows_written=rows_written,
                processed=processed,
                total=total,
                duration_ms=round((time.perf_counter() - batch_started) * 1000, 1),
                eta_s=eta_s,
                **log_fields,
            )
            progress.update(min(99, int(100 * done / span)) if span else 99, f"Processed {processed} / {total} rows")

        if row_filter is None:
            total_pages, rows_per_page = self.repository.get_rawdata_page_stats(table_name)
            pages_per_batch = max(1, round(int(values["batch_size"]) / rows_per_page))
            for start_page in range(0, total_pages, pages_per_batch):
                pages = min(pages_per_batch, total_pages - start_page)
                rows = self.repository.fetch_rawdata_pages(
                    table_name, fetch_columns, start_page, start_page + pages_per_batch
                )
                pages_done = min(start_page + pages_per_batch, total_pages)
                consume(rows, done=pages_done, span=total_pages, start_page=start_page, pages=pages)
        else:
            after_id = ""
            batch_size = int(values["batch_size"])
            while True:
                rows = self.repository.fetch_rawdata_keyset(table_name, fetch_columns, after_id, batch_size, row_filter)
                if not rows:
                    break
                consume(rows, done=min(processed + len(rows), total), span=total)
                after_id = str(rows[-1][layer0.INTERNAL_ID_COLUMN_NAME])
        if rows_written_total:
            self.repository.touch_table(table_name)
            self.repository.vacuum_analyze(layer1.get_catalog_object_type(catalog).layer1_table())
        progress.update(100, "Finished")


def _field_description(field: spec.CatalogField) -> str:
    text = field.description.strip() or field.name
    detail = field.data_type.value
    if field.unit:
        detail = f"{detail}, {field.unit}"
    if text == field.name:
        return f"{field.name} ({detail})"
    return f"{text} ({detail})"


def _selected_expressions(schema: spec.CatalogSchema, values: Mapping[str, Any]) -> dict[str, str]:
    selected: dict[str, str] = {}
    for field in schema.fields:
        source = str(values[field.name]).strip()
        if field.required and not source:
            raise RuntimeError(f"{field.name} is required")
        if source:
            selected[field.name] = source
    if not selected:
        raise RuntimeError("no catalog columns selected")
    return selected


def _require_columns(table_name: str, needed: set[str], available: set[str]) -> None:
    missing = sorted(needed - available)
    if missing:
        raise RuntimeError(f"columns not found in {table_name}: {', '.join(missing)}")
