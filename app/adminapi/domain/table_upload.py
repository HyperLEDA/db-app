import hashlib
import math
import re
import uuid
from collections.abc import Iterable

import astropy.io.votable.ucd as ucd
import numpy as np
import pandas
import structlog
from astropy import units
from astropy import units as u
from astroquery import nasa_ads as ads

from app.adminapi import clients, model, repository
from app.lib import astronomy, concurrency
from app.lib.crossmatch import matching
from app.lib.storage import enums, mapping, postgres
from app.lib.web.errors import NotFoundError, RuleValidationError
from app.specs import adminapi as spec

BIBCODE_REGEX = "^([0-9]{4}[A-Za-z0-9&.]{5}[A-Za-z0-9.]{9}[A-Z.])$"

logger = structlog.stdlib.get_logger()


def _empty_progress() -> spec.TableProgress:
    return spec.TableProgress(
        total_records=0,
        unprocessed=0,
        pending_triage=0,
        resolved_unsubmitted=0,
        submitted=0,
        catalogs={},
        columns={},
    )


def _table_progress_to_presentation(progress: model.TableProgress) -> spec.TableProgress:
    return spec.TableProgress(
        total_records=progress.total_records,
        unprocessed=progress.unprocessed,
        pending_triage=progress.pending_triage,
        resolved_unsubmitted=progress.resolved_unsubmitted,
        submitted=progress.submitted,
        catalogs={
            name: spec.CatalogProgress(structured=catalog.structured) for name, catalog in progress.catalogs.items()
        },
        columns={
            name: spec.ColumnProgress(
                non_null_count=column.non_null_count,
                min=column.min,
                max=column.max,
            )
            for name, column in progress.columns.items()
        },
    )


def _column_meta(schema: postgres.TableInfo, name: str) -> tuple[str, str]:
    col = schema.columns.get(name)
    if col is None:
        return ("", "")
    return (col.description or "", col.unit or "")


def _build_catalog_schema(
    designation_schema: postgres.TableInfo,
    icrs_schema: postgres.TableInfo,
    nature_schema: postgres.TableInfo,
    nature_object_types: dict[str, str],
) -> spec.RecordCatalogSchema:
    design_desc, _ = _column_meta(designation_schema, "design")
    ra_desc, ra_unit = _column_meta(icrs_schema, "ra")
    e_ra_desc, e_ra_unit = _column_meta(icrs_schema, "e_ra")
    dec_desc, dec_unit = _column_meta(icrs_schema, "dec")
    e_dec_desc, e_dec_unit = _column_meta(icrs_schema, "e_dec")
    type_name_desc, _ = _column_meta(nature_schema, "type_name")
    return spec.RecordCatalogSchema(
        designation=spec.RecordDesignationCatalogSchema(
            description=spec.RecordDesignationCatalogDescriptionSchema(name=design_desc),
        ),
        icrs=spec.RecordICRSCatalogSchema(
            unit=spec.RecordICRSCatalogUnitSchema(
                ra=ra_unit,
                ra_error=e_ra_unit,
                dec=dec_unit,
                dec_error=e_dec_unit,
            ),
            description=spec.RecordICRSCatalogDescriptionSchema(
                ra=ra_desc,
                ra_error=e_ra_desc,
                dec=dec_desc,
                dec_error=e_dec_desc,
            ),
        ),
        redshift=spec.RecordRedshiftCatalogSchema(
            description=spec.RecordRedshiftCatalogDescriptionSchema(
                z="Heliocentric redshift",
                z_error="Heliocentric redshift error",
            ),
        ),
        nature=spec.RecordNatureCatalogSchema(
            description=spec.RecordNatureCatalogDescriptionSchema(
                type_name=type_name_desc,
                types=nature_object_types,
            ),
        ),
    )


class TableUploadManager:
    def __init__(
        self,
        repo: repository.Repository,
        clients: clients.Clients,
    ) -> None:
        self._repo = repo
        self.clients = clients

    def create_table(self, r: spec.CreateTableRequest) -> tuple[spec.CreateTableResponse, bool]:
        source_id = ensure_source_id(self._repo, self.clients.ads, r.bibcode)

        for col in r.columns:
            if repository.is_internal_column(col.name):
                raise RuleValidationError(f"{col} is a reserved column name")

        table_info = domain_descriptions_to_data(r.table_name, r.columns, r.description)

        table_resp = self._repo.create_table(
            model.Layer0TableMeta(
                table_info=table_info,
                bibliography_id=source_id,
                datatype=enums.DataType(r.datatype),
                note=r.note,
            ),
        )

        return spec.CreateTableResponse(id=table_resp.table_id), table_resp.created

    def patch_table(self, r: spec.PatchTableRequest) -> spec.PatchTableResponse:
        table_metadata = self._repo.fetch_metadata_by_name(r.table_name)
        columns_by_name = table_metadata.table_info.columns

        if r.new_table_name is not None and r.new_table_name != r.table_name:
            if self._repo.is_raw_table_name_taken(r.new_table_name):
                raise RuleValidationError(f"table name {r.new_table_name!r} is already in use")

        with self._repo.with_tx():
            if r.description is not None:
                self._repo.update_table_metadata(r.table_name, r.description)
            if r.note is not None:
                self._repo.update_table_note(r.table_name, r.note)
            if r.datatype is not None:
                self._repo.update_table_datatype(r.table_name, r.datatype)
            if r.status is not None:
                self._repo.update_table_status(r.table_name, r.status)

            for column_name, column_spec in r.columns.items():
                if repository.is_internal_column(column_name) or column_name not in columns_by_name:
                    raise NotFoundError("column", column_name)

                column_metadata = columns_by_name[column_name]
                if column_spec.ucd is not None:
                    column_metadata.ucd = column_spec.ucd
                if column_spec.unit is not None:
                    column_metadata.unit = get_unit(column_spec.unit).to_string()
                if column_spec.description is not None:
                    column_metadata.description = column_spec.description
                if column_spec.ucd is not None or column_spec.unit is not None or column_spec.description is not None:
                    self._repo.update_column_metadata(r.table_name, column_metadata)

            if r.new_table_name is not None and r.new_table_name != r.table_name:
                self._repo.rename_raw_table(r.table_name, r.new_table_name)

        return spec.PatchTableResponse()

    def add_data(self, r: spec.AddDataRequest) -> spec.AddDataResponse:
        data_df = pandas.DataFrame.from_records(r.data)
        for col_name in data_df.columns:
            if repository.is_internal_column(str(col_name)):
                raise RuleValidationError(f"{col_name} is a reserved column name")
        data_df[repository.ROW_HASH_COLUMN_NAME] = pandas.Series(
            _compute_row_hashes(r.table_name, data_df),
            dtype=object,
        )
        data_df = data_df.drop_duplicates(subset=repository.ROW_HASH_COLUMN_NAME, keep="last")

        with self._repo.with_tx():
            self._repo.insert_raw_data(
                model.Layer0RawData(
                    table_name=r.table_name,
                    data=data_df,
                ),
            )

        return spec.AddDataResponse()

    def get_table_list(self, r: spec.GetTableListRequest) -> spec.GetTableListResponse:
        items = self._repo.search_tables(r.query, r.page_size, r.page, r.statuses)
        tables: list[spec.TableListItem] = []
        for item in items:
            progress = (
                _table_progress_to_presentation(item.statistics) if item.statistics is not None else _empty_progress()
            )
            tables.append(
                spec.TableListItem(
                    name=item.table_name,
                    description=item.description,
                    note=item.note,
                    num_entries=progress.total_records,
                    num_fields=item.num_fields,
                    modification_dt=item.modification_dt,
                    bibcode=item.bibcode,
                    status=item.status,
                    progress=progress,
                )
            )
        return spec.GetTableListResponse(tables=tables)

    def get_table(self, r: spec.GetTableRequest) -> spec.GetTableResponse:
        meta = self._repo.fetch_metadata_by_name(r.table_name)

        bibliography = self._repo.get_source_by_id(meta.bibliography_id)

        if meta.table_id is None:
            raise RuntimeError(f"Table {r.table_name} has no ID")

        metadata = {
            "datatype": meta.datatype,
            "status": meta.status,
            "modification_dt": meta.modification_dt,
        }

        progress = (
            _table_progress_to_presentation(meta.statistics) if meta.statistics is not None else _empty_progress()
        )

        return spec.GetTableResponse(
            id=meta.table_id,
            description=meta.table_info.description or "",
            note=meta.note,
            column_info=_column_info_to_presentation(meta.table_info.columns.values()),
            meta=metadata,
            bibliography=_bibliography_to_presentation(bibliography),
            progress=progress,
        )

    def get_records(self, r: spec.GetRecordsRequest) -> spec.GetRecordsResponse:
        has_pgc = None
        if r.upload_status == spec.UploadStatus.UPLOADED:
            has_pgc = True
        elif r.upload_status == spec.UploadStatus.PENDING:
            has_pgc = False

        triage_filter = r.triage_status.value if r.triage_status is not None else None
        order_direction = "desc" if r.before_id is not None else "asc"
        errgr = concurrency.ErrorGroup()
        records_task = errgr.run(
            self._repo.fetch_records,
            table_name=r.table_name,
            limit=r.page_size,
            row_offset=r.page * r.page_size,
            order_direction=order_direction,
            has_pgc=has_pgc,
            pgc_value=r.pgc,
            triage_status=triage_filter,
            record_id=r.record_id,
            after_id=r.after_id,
            before_id=r.before_id,
        )
        schema_task: concurrency.TaskResult[postgres.TableInfo] | None = None
        if r.table_name is not None:
            schema_task = errgr.run(_load_raw_schema, self._repo, r.table_name)
        designation_schema_task = errgr.run(
            self._repo.get_table_metadata,
            "designation",
            "data",
        )
        icrs_schema_task = errgr.run(
            self._repo.get_table_metadata,
            "icrs",
            "data",
        )
        nature_schema_task = errgr.run(
            self._repo.get_table_metadata,
            "nature",
            "data",
        )
        nature_object_types_task = errgr.run(
            self._repo.get_nature_object_types,
        )
        errgr.wait()

        raw_records = records_task.result()
        schema_info = schema_task.result() if schema_task is not None else None
        designation_schema = designation_schema_task.result()
        icrs_schema = icrs_schema_task.result()
        nature_schema = nature_schema_task.result()
        nature_object_types_rows = nature_object_types_task.result()
        nature_object_types = {row["type_name"]: row["description"] for row in nature_object_types_rows}

        record_ids = [rec.id for rec in raw_records]
        candidate_pgcs = sorted({pgc for rec in raw_records for pgc in rec.crossmatch_candidates})

        catalog_errgr = concurrency.ErrorGroup()
        designation_task = catalog_errgr.run(
            self._repo.get_designation_records,
            record_ids,
        )
        icrs_task = catalog_errgr.run(
            self._repo.get_icrs_records,
            record_ids,
        )
        redshift_task = catalog_errgr.run(
            self._repo.get_redshift_records,
            record_ids,
        )
        nature_task = catalog_errgr.run(
            self._repo.get_nature_records,
            record_ids,
        )
        comparison_task = catalog_errgr.run(
            self._repo.get_layer2_objects,
            candidate_pgcs,
        )
        photometry_task = catalog_errgr.run(self._repo.get_photometry, record_ids, candidates=False)
        candidate_photometry_task = catalog_errgr.run(self._repo.get_photometry, candidate_pgcs, candidates=True)
        catalog_errgr.wait()
        designation_records = designation_task.result()
        icrs_records = icrs_task.result()
        redshift_records = redshift_task.result()
        nature_records = nature_task.result()
        comparison_objects = comparison_task.result()
        photometry = photometry_task.result()
        candidate_photometry = candidate_photometry_task.result()

        records_list: list[spec.Record] = []
        for rec, dr, ir, rr, nr in zip(
            raw_records,
            designation_records,
            icrs_records,
            redshift_records,
            nature_records,
            strict=True,
        ):
            redshift = (
                spec.RecordRedshiftCatalog(
                    z=astronomy.heliocentric_cz_to_z(rr.cz * u.Unit("km/s")),
                    z_error=astronomy.heliocentric_cz_to_z(rr.e_cz * u.Unit("km/s")),
                )
                if rr
                else None
            )
            records_list.append(
                spec.Record(
                    id=rec.id,
                    table_name=rec.table_name,
                    original_data=rec.original_data,
                    pgc=rec.pgc,
                    crossmatch=spec.RecordCrossmatchInfo(
                        triage_status=spec.CrossmatchTriageStatus(rec.triage_status),
                        candidates=_crossmatch_candidates(
                            rec.crossmatch_candidates,
                            comparison_objects,
                            ir,
                            redshift,
                            nr.type_name if nr else None,
                            candidate_photometry,
                        ),
                    ),
                    catalogs=spec.RecordCatalogValues(
                        designation=spec.RecordDesignationCatalog(name=dr.design) if dr else None,
                        icrs=spec.RecordICRSCatalog(
                            ra=ir.ra,
                            ra_error=ir.e_ra,
                            dec=ir.dec,
                            dec_error=ir.e_dec,
                        )
                        if ir
                        else None,
                        redshift=redshift,
                        nature=spec.RecordNatureCatalog(type_name=nr.type_name) if nr else None,
                        photometry=photometry.get(rec.id, []),
                    ),
                )
            )

        description_data: dict[str, str] = {}
        unit_data: dict[str, str] = {}
        ucd_data: dict[str, str] = {}
        schema_columns = schema_info.columns.values() if schema_info is not None else ()
        for col in schema_columns:
            if repository.is_internal_column(col.name):
                continue
            if col.description is not None:
                description_data[col.name] = col.description
            if col.unit is not None:
                unit_data[col.name] = col.unit
            if col.ucd is not None:
                ucd_data[col.name] = col.ucd

        catalog_schema = _build_catalog_schema(
            designation_schema,
            icrs_schema,
            nature_schema,
            nature_object_types,
        )
        record_schema = spec.RecordSchema(
            original_data=spec.RecordOriginalDataSchema(
                description=description_data,
                ucd=ucd_data,
                unit=unit_data,
            ),
            catalogs=catalog_schema,
        )
        return spec.GetRecordsResponse(records=records_list, schema=record_schema)


def _crossmatch_candidates(
    pgcs: list[int],
    objects: dict[int, model.Layer2Object],
    record_icrs: model.ICRSRecord | None,
    record_redshift: spec.RecordRedshiftCatalog | None,
    record_nature: str | None,
    photometry: dict[int, list[spec.RecordPhotometryMeasurement]],
) -> list[spec.RecordCrossmatchCandidate]:
    candidates: list[spec.RecordCrossmatchCandidate] = []
    for pgc in pgcs:
        comparison = _candidate_comparison(objects.get(pgc), record_icrs)
        comparison.photometry = photometry.get(pgc, [])
        candidates.append(
            spec.RecordCrossmatchCandidate(
                pgc=pgc,
                comparison=comparison,
                statistics=_candidate_statistics(record_icrs, record_redshift, record_nature, comparison),
            )
        )
    return candidates


def _candidate_statistics(
    record_icrs: model.ICRSRecord | None,
    record_redshift: spec.RecordRedshiftCatalog | None,
    record_nature: str | None,
    comparison: spec.RecordCrossmatchCandidateComparison,
) -> spec.RecordCrossmatchCandidate.Statistics:
    chi_squared: dict[str, float] = {}
    if record_icrs is not None and comparison.icrs is not None:
        coordinates = _coordinates_chi_squared(record_icrs, comparison.icrs)
        if coordinates is not None:
            chi_squared["coordinates"] = coordinates

    if record_redshift is not None and comparison.redshift is not None:
        redshift = _chi_squared(
            record_redshift.z - comparison.redshift.z,
            record_redshift.z_error,
            comparison.redshift.z_error,
        )
        if redshift is not None:
            chi_squared["redshift"] = redshift

    nature_penalty = _nature_penalty(record_nature, comparison.nature.type_name if comparison.nature else None)
    if nature_penalty:
        chi_squared["nature"] = nature_penalty

    total = sum(chi_squared.values()) if chi_squared else None
    has_coordinates = "coordinates" in chi_squared
    has_redshift = "redshift" in chi_squared
    if total is None or not (has_coordinates or has_redshift):
        return spec.RecordCrossmatchCandidate.Statistics(p=None, chi_squared_total=total, chi_squared=chi_squared)

    # Nature shifts the score without adding a degree of freedom.
    half_chi_squared = total / 2
    if not has_coordinates:
        p = math.erfc(math.sqrt(half_chi_squared))
    elif not has_redshift:
        p = math.exp(-half_chi_squared)
    else:
        p = math.erfc(math.sqrt(half_chi_squared)) + 2 * math.exp(-half_chi_squared) * math.sqrt(
            half_chi_squared / math.pi
        )
    return spec.RecordCrossmatchCandidate.Statistics(p=p, chi_squared_total=total, chi_squared=chi_squared)


def _nature_penalty(record_type: str | None, candidate_type: str | None) -> float:
    group_types = {"ClG", "M2", "M3", "M+"}
    if (record_type in group_types) != (candidate_type in group_types):
        return 25.0
    galaxy_types = {"G", "ext"}
    if (record_type == "*" and candidate_type in galaxy_types) or (
        candidate_type == "*" and record_type in galaxy_types
    ):
        return 4.0
    return 0.0


def _coordinates_chi_squared(record: model.ICRSRecord, candidate: spec.RecordICRSCatalog) -> float | None:
    delta_ra = candidate.ra - record.ra
    if not math.isfinite(delta_ra) or not (-90 <= record.dec <= 90 and -90 <= candidate.dec <= 90):
        return None

    # RA uncertainties are projected onto the sky, so compare them with the east-west offset.
    mean_dec = math.radians((record.dec + candidate.dec) / 2)
    east = math.remainder(delta_ra, 360) * math.cos(mean_dec)
    north = candidate.dec - record.dec
    ra_chi_squared = _chi_squared(east, record.e_ra, candidate.ra_error)
    dec_chi_squared = _chi_squared(north, record.e_dec, candidate.dec_error)
    if ra_chi_squared is None or dec_chi_squared is None:
        return None
    return ra_chi_squared + dec_chi_squared


def _chi_squared(residual: float, record_error: float, candidate_error: float) -> float | None:
    if not (0 < record_error < math.inf and 0 < candidate_error < math.inf):
        return None
    normalized = residual / math.hypot(record_error, candidate_error)
    value = normalized * normalized
    return value if math.isfinite(value) else None


def _candidate_comparison(
    obj: model.Layer2Object | None,
    record_icrs: model.ICRSRecord | None,
) -> spec.RecordCrossmatchCandidateComparison:
    if obj is None:
        return spec.RecordCrossmatchCandidateComparison(
            designation=None,
            icrs=None,
            redshift=None,
            nature=None,
            separation=None,
        )

    icrs = None
    if obj.ra is not None and obj.e_ra is not None and obj.dec is not None and obj.e_dec is not None:
        icrs = spec.RecordICRSCatalog(ra=obj.ra, ra_error=obj.e_ra, dec=obj.dec, dec_error=obj.e_dec)

    redshift = None
    if obj.cz is not None and obj.e_cz is not None:
        redshift = spec.RecordRedshiftCatalog(
            z=astronomy.heliocentric_cz_to_z(obj.cz * u.Unit("km/s")),
            z_error=astronomy.heliocentric_cz_to_z(obj.e_cz * u.Unit("km/s")),
        )

    separation = None
    if record_icrs is not None and icrs is not None:
        separation = matching.angular_distance_deg(record_icrs.ra, record_icrs.dec, icrs.ra, icrs.dec) * 3600.0

    return spec.RecordCrossmatchCandidateComparison(
        designation=spec.RecordDesignationCatalog(name=obj.name) if obj.name else None,
        icrs=icrs,
        redshift=redshift,
        nature=spec.RecordNatureCatalog(type_name=obj.type_name) if obj.type_name else None,
        separation=separation,
    )


def _load_raw_schema(repo: repository.Repository, table_name: str) -> postgres.TableInfo:
    try:
        return repo.get_table_metadata(repository.RAWDATA_SCHEMA, table_name)
    except Exception as exc:
        logger.error("Failed to load raw table schema", table_name=table_name, exc_info=exc)
        return postgres.TableInfo(schema=repository.RAWDATA_SCHEMA, name=table_name)


def _bibliography_to_presentation(bib: model.Bibliography) -> spec.Bibliography:
    return spec.Bibliography(title=bib.title, authors=bib.author, year=bib.year, bibcode=bib.code)


def _column_info_to_presentation(columns: Iterable[postgres.ColumnInfo]) -> list[spec.ColumnDescription]:
    res = []

    for col in columns:
        if repository.is_internal_column(col.name):
            continue

        res.append(
            spec.ColumnDescription(
                name=col.name,
                data_type=spec.postgres_type_to_datatype(col.data_type),
                ucd=col.ucd,
                unit=col.unit,
                description=col.description,
            )
        )

    return res


def _compute_row_hashes(table_name: str, data_df: pandas.DataFrame) -> list[uuid.UUID]:
    columns = sorted(data_df.columns.tolist())
    numeric = [c for c in columns if isinstance(data_df[c].dtype, np.dtype) and data_df[c].dtype.kind in "iufb"]
    other = [c for c in columns if c not in set(numeric)]
    num_rows = len(data_df)

    # Numeric columns are hashed as raw bytes in one vectorized step: calling repr on every float is the bottleneck.
    numeric_width = 0
    numeric_flat = b""
    if numeric:
        blocks = [np.ascontiguousarray(data_df[c].to_numpy()).view(np.uint8).reshape(num_rows, -1) for c in numeric]
        block = np.concatenate(blocks, axis=1)
        numeric_width = block.shape[1]
        numeric_flat = block.tobytes()

    other_rows = [
        "\x1f".join(map(repr, values)).encode() for values in data_df[other].itertuples(index=False, name=None)
    ]

    numeric_layout = ",".join(f"{c}:{data_df[c].dtype.str}" for c in numeric)
    prefix = f"{table_name}\x1e{numeric_layout}\x1e{'\x1f'.join(other)}\x1e".encode()

    hashes: list[uuid.UUID] = []
    for i in range(num_rows):
        row = numeric_flat[i * numeric_width : (i + 1) * numeric_width] + b"\x1e" + other_rows[i]
        digest = hashlib.blake2b(prefix + row, digest_size=16).digest()
        hashes.append(uuid.UUID(bytes=digest))
    return hashes


def ensure_source_id(repo: repository.Repository, ads_client: ads.ADSClass, code: str) -> int:
    if not re.match(BIBCODE_REGEX, code):
        try:
            entry_id = repo.get_source_entry(code).id
        except RuntimeError as e:
            raise RuleValidationError(f"source with code '{code}' not found") from e

        return entry_id

    try:
        publication = ads_client.query_simple(f'bibcode:"{code}"')[0]
    except RuntimeError as e:
        raise RuleValidationError(f"bibcode '{code}' not found in ADS") from e

    title = publication["title"][0]
    authors = list(publication["author"])
    # for some reason ADS sends both 2016-00-00 and 2016-02-00 formats.
    # since we do not care about the months, we only take year.
    year = int(str(publication["pubdate"])[:4])

    return repo.create_bibliography(code, year, authors, title)


def get_unit(u: str) -> units.Unit:
    # astropy does not support "log" as a function on unit, so we need to explicitly change it to "dex".
    # this might cause issues if the unit is a log-log unit or "10 * log" since we will only change the first log.
    # however, as of writing, astropy does not support such units anyway.
    if u.startswith("log(") and u.endswith(")"):
        u = f"dex({u[4:-1]})"

    try:
        return units.Unit(u)
    except ValueError:
        raise RuleValidationError(f"unknown unit: '{u}'") from None


def domain_descriptions_to_data(
    table_name: str,
    columns: list[spec.ColumnDescription],
    description: str | None = None,
) -> postgres.TableInfo:
    result: dict[str, postgres.ColumnInfo] = {
        repository.INTERNAL_ID_COLUMN_NAME: postgres.ColumnInfo(
            name=repository.INTERNAL_ID_COLUMN_NAME,
            data_type=mapping.TYPE_BIGINT,
            description=None,
            unit=None,
            ucd=None,
            not_null=True,
        ),
        repository.ROW_HASH_COLUMN_NAME: postgres.ColumnInfo(
            name=repository.ROW_HASH_COLUMN_NAME,
            data_type=mapping.TYPE_UUID,
            description=None,
            unit=None,
            ucd=None,
            not_null=True,
        ),
    }

    for col in columns:
        data_type = col.data_type.strip()
        unit = None
        col_description = col.description

        if data_type not in mapping.type_map:
            raise RuleValidationError(f"unknown type of data: '{col.data_type}'")

        if col.unit is not None:
            try:
                unit = get_unit(col.unit).to_string()
            except RuleValidationError:
                logger.error("Failed to parse unit, ignoring", unit=col.unit, column=col.name)
                col_description = f"{col_description or ''} (unit {col.unit})".lstrip()

        if ucd is not None and not ucd.check_ucd(col.ucd, check_controlled_vocabulary=False):
            raise RuleValidationError(f"invalid or unknown UCD: {col.ucd}")

        if col.name in result:
            raise RuleValidationError(f"duplicate column name: {col.name}")

        result[col.name] = postgres.ColumnInfo(
            name=col.name,
            data_type=mapping.type_map[data_type],
            unit=unit,
            ucd=col.ucd,
            description=col_description,
        )

    return postgres.TableInfo(
        schema=repository.RAWDATA_SCHEMA,
        name=table_name,
        description=description,
        columns=result,
        primary_keys={repository.INTERNAL_ID_COLUMN_NAME},
    )
