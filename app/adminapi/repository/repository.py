from collections.abc import Sequence
from typing import Any, final

import structlog
from astropy import table
from psycopg import sql

from app.adminapi import model
from app.adminapi.repository import common, layer1, metadata, references
from app.adminapi.repository import model as repo_model
from app.adminapi.repository.layer0 import records, tables
from app.catalogs import layer1 as layer1_catalogs
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.crossmatch import submit as crossmatch_submit
from app.lib.crossmatch import submit_manual as crossmatch_submit_manual
from app.lib.crossmatch import submit_v2 as crossmatch_submit_v2
from app.lib.storage import enums, postgres
from app.specs import adminapi as spec


@final
class Repository(postgres.TransactionalPGRepository):
    def __init__(self, storage: postgres.PgStorage, logger: structlog.stdlib.BoundLogger) -> None:
        self._logger = logger
        super().__init__(storage)

        self._common = common.CommonRepository(storage, logger)
        self._layer0_tables = tables.Layer0TableRepository(storage)
        self._layer0_records = records.Layer0RecordRepository(storage)
        self._layer1 = layer1.Layer1Repository(storage, logger)
        self._metadata = metadata.MetadataRepository(storage)
        self._references = references.ReferencesRepository(storage, logger)

    def create_bibliography(self, code: str, year: int, authors: list[str], title: str) -> int:
        return self._common.create_bibliography(code, year, authors, title)

    def get_source_entry(self, source_name: str) -> model.Bibliography:
        return self._common.get_source_entry(source_name)

    def get_source_by_id(self, source_id: int) -> model.Bibliography:
        return self._common.get_source_by_id(source_id)

    def register_pgcs(self, pgcs: list[int]) -> None:
        return self._common.register_pgcs(pgcs)

    def get_existing_pgcs(self, pgcs: list[int]) -> set[int]:
        return self._common.get_existing_pgcs(pgcs)

    def get_table_metadata(self, schema_name: str, table_name: str) -> postgres.TableInfo:
        return self._common.get_table_metadata(schema_name, table_name)

    def get_nature_object_types(self) -> list[dict]:
        return self._common.get_nature_object_types()

    def create_table(self, data: model.Layer0TableMeta) -> model.Layer0CreationResponse:
        return self._layer0_tables.create_table(data)

    def insert_raw_data(self, data: model.Layer0RawData) -> None:
        return self._layer0_tables.insert_raw_data(data)

    def fetch_table(
        self,
        table_name: str,
        offset: int | None = None,
        columns: list[str] | None = None,
        order_column: str | None = None,
        order_direction: str = "asc",
        limit: int | None = None,
    ) -> table.Table:
        return self._layer0_tables.fetch_table(table_name, offset, columns, order_column, order_direction, limit)

    def fetch_raw_data(
        self,
        table_name: str,
        offset: int | None = None,
        columns: list[str] | None = None,
        order_column: str | None = None,
        order_direction: str = "asc",
        limit: int | None = None,
        row_offset: int | None = None,
    ) -> model.Layer0RawData:
        return self._layer0_tables.fetch_raw_data(
            table_name,
            offset,
            columns,
            order_column,
            order_direction,
            limit,
            row_offset,
        )

    def fetch_records(
        self,
        table_name: str | None,
        limit: int,
        row_offset: int,
        order_direction: str = "asc",
        has_pgc: bool | None = None,
        pgc_value: int | None = None,
        triage_status: str | None = None,
        record_id: int | None = None,
        after_id: int | None = None,
        before_id: int | None = None,
    ) -> list[model.TableRecord]:
        return self._layer0_tables.fetch_records(
            table_name,
            limit,
            row_offset,
            order_direction,
            has_pgc,
            pgc_value,
            triage_status,
            record_id,
            after_id,
            before_id,
        )

    def count_rawdata(self, table_name: str, row_filter: sql.Composable | None = None) -> tuple[int, int]:
        return self._layer0_tables.count_rawdata(table_name, row_filter)

    def sample_rawdata(
        self,
        table_name: str,
        columns: Sequence[str],
        limit: int,
        row_filter: sql.Composable | None = None,
    ) -> list[dict[str, Any]]:
        return self._layer0_tables.sample_rawdata(table_name, columns, limit, row_filter)

    def fetch_metadata(self, table_name: str) -> model.Layer0TableMeta:
        return self._layer0_tables.fetch_metadata(table_name)

    def fetch_metadata_by_name(self, table_name: str) -> model.Layer0TableMeta:
        return self._layer0_tables.fetch_metadata_by_name(table_name)

    def search_tables(
        self,
        query: str,
        page_size: int,
        page: int,
        statuses: list[enums.TableStatus],
    ) -> list[model.Layer0TableListItem]:
        return self._layer0_tables.search_tables(query, page_size, page, statuses)

    def update_column_metadata(self, table_name: str, column: postgres.ColumnInfo) -> None:
        return self._layer0_tables.update_column_metadata(table_name, column)

    def update_table_metadata(self, table_name: str, description: str) -> None:
        return self._layer0_tables.update_table_metadata(table_name, description)

    def update_table_note(self, table_name: str, note: str | None) -> None:
        return self._layer0_tables.update_table_note(table_name, note)

    def update_table_datatype(self, table_name: str, datatype: enums.DataType) -> None:
        return self._layer0_tables.update_table_datatype(table_name, datatype)

    def update_table_status(self, table_name: str, status: enums.TableStatus) -> None:
        return self._layer0_tables.update_table_status(table_name, status)

    def is_raw_table_name_taken(self, table_name: str) -> bool:
        return self._layer0_tables.is_raw_table_name_taken(table_name)

    def rename_raw_table(self, old_table_name: str, new_table_name: str) -> None:
        return self._layer0_tables.rename_raw_table(old_table_name, new_table_name)

    def register_records(self, table_name: str, record_ids: Sequence[int]) -> None:
        return self._layer0_records.register_records(table_name, record_ids)

    def set_crossmatch_results(self, rows: list[tuple[int, enums.RecordTriageStatus, list[int]]]) -> None:
        return self._layer0_records.set_crossmatch_results(rows)

    def sample_crossmatch_records(
        self,
        table_name: str,
        limit: int,
        row_filter: sql.Composable | None = None,
    ) -> tuple[list[int], int, int]:
        return self._layer0_records.sample_crossmatch_records(table_name, limit, row_filter)

    def fetch_crossmatch_inputs(
        self,
        table_name: str,
        record_ids: Sequence[int],
        pgc_column: str | None,
        radius_deg: float,
        *,
        include_redshift: bool,
        include_nature: bool,
    ) -> list[dict[str, Any]]:
        return self._layer0_records.fetch_crossmatch_inputs(
            table_name,
            record_ids,
            pgc_column,
            radius_deg,
            include_redshift=include_redshift,
            include_nature=include_nature,
        )

    def preview_select_crossmatch(
        self,
        table_name: str,
        record_ids: Sequence[int],
        channels: Sequence[crossmatch_selection.SearchChannel],
        *,
        row_limit: int,
    ) -> crossmatch_selection.PreviewSelectionResult:
        return self._layer0_records.preview_select_crossmatch(
            table_name,
            record_ids,
            channels,
            row_limit=row_limit,
        )

    def layer2_pgcs(self, pgcs: list[int]) -> set[int]:
        return self._layer0_records.layer2_pgcs(pgcs)

    def get_layer2_objects(self, pgcs: Sequence[int]) -> dict[int, model.Layer2Object]:
        return self._layer0_records.get_layer2_objects(pgcs)

    def get_photometry(
        self, ids: Sequence[int], *, candidates: bool
    ) -> dict[int, list[spec.RecordPhotometryMeasurement]]:
        if not ids:
            return {}
        relation = "layer2.photometry" if candidates else "photometry.total"
        key = "pgc" if candidates else "record_id"
        rows = self._storage.query(
            f"SELECT p.{key} AS id, b.waveref AS wavelength, p.mag, p.e_mag "
            f"FROM {relation} AS p JOIN photometry.calib_bands AS cb ON p.band = cb.id "
            f"JOIN photometry.bands AS b ON cb.band = b.id WHERE p.{key} = ANY(%s) "
            "AND p.mag IS NOT NULL AND b.waveref > 0 ORDER BY b.waveref",
            params=[list(ids)],
        )
        result: dict[int, list[spec.RecordPhotometryMeasurement]] = {}
        for row in rows:
            result.setdefault(int(row["id"]), []).append(
                spec.RecordPhotometryMeasurement(
                    wavelength=float(row["wavelength"]),
                    mag=float(row["mag"]),
                    e_mag=float(row["e_mag"]) if row["e_mag"] is not None else None,
                )
            )
        return result

    def upsert_pgc(self, pgcs: dict[int, int | None]) -> None:
        return self._layer0_records.upsert_pgc(pgcs)

    def assign_record_pgcs(self, record_ids: Sequence[int]) -> None:
        return self._layer0_records.assign_record_pgcs(record_ids)

    def preview_submit_crossmatch(
        self, selection: crossmatch_submit.SubmitSelection, sample_size: int
    ) -> list[dict[str, Any]]:
        return self._layer0_records.preview_submit_crossmatch(selection, sample_size)

    def estimate_submit_eligible_percent(self, selection: crossmatch_submit.SubmitSelection) -> float:
        return self._layer0_records.estimate_submit_eligible_percent(selection)

    def preview_submit_crossmatch_v2(
        self, selection: crossmatch_submit_v2.SubmitV2Selection, sample_size: int
    ) -> tuple[list[crossmatch_submit_v2.SubmitV2Decision], float, int]:
        return self._layer0_records.preview_submit_crossmatch_v2(selection, sample_size)

    def preview_submit_crossmatch_v2_rows(
        self, decisions: list[crossmatch_submit_v2.SubmitV2Decision]
    ) -> list[dict[str, Any]]:
        return self._layer0_records.preview_submit_crossmatch_v2_rows(decisions)

    def preview_submit_crossmatch_manual(
        self, selection: crossmatch_submit_manual.SubmitManualSelection, sample_size: int
    ) -> tuple[list[crossmatch_submit_manual.SubmitManualDecision], int]:
        return self._layer0_records.preview_submit_crossmatch_manual(selection, sample_size)

    def preview_submit_crossmatch_manual_rows(
        self, decisions: list[crossmatch_submit_manual.SubmitManualDecision]
    ) -> list[dict[str, Any]]:
        return self._layer0_records.preview_submit_crossmatch_manual_rows(decisions)

    def merge_pgcs(self, merges: list[tuple[int, list[int]]]) -> int:
        return self._layer0_records.merge_pgcs(merges)

    def get_column_units(self, catalog: layer1_catalogs.Catalog) -> dict[str, str]:
        return self._layer1.get_column_units(catalog)

    def save_structured_data(
        self,
        table: str,
        columns: list[str],
        ids: Sequence[int],
        data: list[list[Any]],
        conflict_keys: list[str] | None = None,
    ) -> None:
        return self._layer1.save_structured_data(table, columns, ids, data, conflict_keys)

    def probe_structured_insert(
        self,
        table: str,
        columns: list[str],
        ids: Sequence[int],
        data: list[list[Any]],
        conflict_keys: list[str] | None = None,
    ) -> None:
        return self._layer1.probe_structured_insert(table, columns, ids, data, conflict_keys)

    def get_designation_records(self, record_ids: Sequence[int]) -> list[model.DesignationRecord | None]:
        return self._layer1.get_designation_records(record_ids)

    def get_icrs_records(self, record_ids: Sequence[int]) -> list[model.ICRSRecord | None]:
        return self._layer1.get_icrs_records(record_ids)

    def get_redshift_records(self, record_ids: Sequence[int]) -> list[model.RedshiftRecord | None]:
        return self._layer1.get_redshift_records(record_ids)

    def get_nature_records(self, record_ids: Sequence[int]) -> list[model.NatureRecord | None]:
        return self._layer1.get_nature_records(record_ids)

    def query_with_metadata(
        self,
        query: str,
        max_rows: int,
        *,
        timeout_seconds: float | None = None,
    ) -> repo_model.QueryWithMetadataResult:
        kwargs: dict[str, float] = {}
        if timeout_seconds is not None:
            kwargs["timeout_seconds"] = timeout_seconds
        return self._metadata.query_with_metadata(query, max_rows, **kwargs)

    def get_reference_table_metadata(
        self,
        schema_name: str,
        table_name: str,
    ) -> references.ReferenceTableInfo:
        return self._references.get_table_metadata(schema_name, table_name)

    def list_reference_tables(self) -> list[tuple[str, str]]:
        return self._references.list_reference_tables()

    def count_reference_rows(
        self,
        schema: str,
        table: str,
        query: str,
        column_names: list[str],
    ) -> int:
        return self._references.count_rows(schema, table, query, column_names)

    def list_reference_rows(
        self,
        schema: str,
        table: str,
        query: str,
        column_names: list[str],
        primary_key_columns: list[str],
        page: int,
        page_size: int,
    ) -> list[dict]:
        return self._references.list_rows(schema, table, query, column_names, primary_key_columns, page, page_size)

    def count_reference_options(
        self,
        schema: str,
        table: str,
        query: str,
        column_names: list[str],
    ) -> int:
        return self._references.count_reference_options(schema, table, query, column_names)

    def list_reference_options(
        self,
        schema: str,
        table: str,
        query: str,
        column_names: list[str],
        primary_key_columns: list[str],
        page: int,
        page_size: int,
    ) -> list[dict]:
        return self._references.list_reference_options(
            schema,
            table,
            query,
            column_names,
            primary_key_columns,
            page,
            page_size,
        )

    def get_reference_row_by_key(
        self,
        schema: str,
        table: str,
        primary_key_columns: list[str],
        key: dict,
    ) -> dict | None:
        return self._references.get_row_by_key(schema, table, primary_key_columns, key)

    def reference_foreign_key_exists(
        self,
        schema: str,
        table: str,
        column: str,
        value: object,
    ) -> bool:
        return self._references.foreign_key_exists(schema, table, column, value)

    def insert_reference_row(self, schema: str, table: str, values: dict) -> None:
        return self._references.insert_row(schema, table, values)

    def update_reference_row(
        self,
        schema: str,
        table: str,
        primary_key_columns: list[str],
        key: dict,
        changes: dict,
    ) -> int:
        return self._references.update_row(schema, table, primary_key_columns, key, changes)
