import math
from collections.abc import Mapping, Sequence
from typing import Any, final

import structlog
from astropy import units as u

from app.catalogs import layer2
from app.dataapi import model
from app.dataapi.repository import model as repo_model
from app.lib import astronomy, concurrency
from app.lib.storage import postgres

_ONE_TO_ONE_CATALOGS = frozenset(
    {
        layer2.Catalog.OBJECTS,
        layer2.Catalog.REDSHIFT,
        layer2.Catalog.MORPHOLOGY,
        layer2.Catalog.GEOMETRY,
    }
)

_ONE_TO_MANY_CATALOGS = frozenset(
    {
        layer2.Catalog.ADDITIONAL_DESIGNATIONS,
        layer2.Catalog.NOTE,
        layer2.Catalog.PHOTOMETRY,
        layer2.Catalog.CORRECTED_CZ,
        layer2.Catalog.DISTANCE,
    }
)


def _description_from_param(param: Any) -> str | None:
    if param is None:
        return None
    if not isinstance(param, dict):
        return None
    d = param.get("description")
    if d is None:
        return None
    return str(d) if d != "" else None


def _infer_column_sample(column: str, rows: list[dict[str, Any]]) -> object | None:
    for row in rows:
        value = row[column]
        if value is not None:
            return value
    return None


_TAP_SYNC_QUERY_TIMEOUT_SECONDS = 20
_SPHERE_RADIUS_M = 6371008.7714


def _has_sql_wildcard(name: str) -> bool:
    return "%" in name or "_" in name


@final
class Repository(postgres.TransactionalPGRepository):
    def __init__(self, storage: postgres.PgStorage, logger: structlog.stdlib.BoundLogger) -> None:
        self._logger = logger
        super().__init__(storage)

    def find_pgcs_by_designation(self, name: str, limit: int, offset: int) -> list[int]:
        if _has_sql_wildcard(name):
            return self._find_pgcs_by_designation_pattern(name, limit, offset)
        return self._find_pgcs_by_designation_exact(name, limit, offset)

    def _find_pgcs_by_designation_exact(self, name: str, limit: int, offset: int) -> list[int]:
        rows = self._storage.query(
            """
            SELECT pgc
            FROM (
                SELECT DISTINCT r.pgc AS pgc
                FROM designation.data AS d
                JOIN layer0.records AS r ON r.id = d.record_id
                WHERE d.design = %s
                  AND r.pgc IS NOT NULL
            ) matches
            ORDER BY pgc
            LIMIT %s OFFSET %s
            """,
            params=[name, limit, offset],
        )
        return [int(row["pgc"]) for row in rows]

    def _find_pgcs_by_designation_pattern(self, name: str, limit: int, offset: int) -> list[int]:
        rows = self._storage.query(
            """
            SELECT pgc
            FROM (
                SELECT DISTINCT ON (pgc)
                    pgc,
                    CASE
                        WHEN design ILIKE %s THEN 0
                        WHEN design ILIKE %s THEN 1
                        ELSE 2
                    END AS match_class,
                    strpos(lower(design), lower(%s)) AS match_pos,
                    length(design) AS design_len
                FROM layer2.designations
                WHERE design ILIKE %s
                ORDER BY pgc, match_class, match_pos, design_len
            ) best
            ORDER BY match_class, match_pos, design_len, pgc
            LIMIT %s OFFSET %s
            """,
            params=[name, f"{name}%", name, name, limit, offset],
        )
        return [int(row["pgc"]) for row in rows]

    def find_pgcs_by_equatorial(
        self,
        ra: float,
        dec: float,
        radius: u.Quantity,
        limit: int,
        offset: int,
    ) -> list[int]:
        radius_m = math.radians(astronomy.to(radius, "deg")) * _SPHERE_RADIUS_M
        rows = self._storage.query(
            """
            SELECT pgc
            FROM layer2.objects
            WHERE ra IS NOT NULL
              AND dec IS NOT NULL
              AND ST_DWithin(
                ST_MakePoint(%s, %s)::geography,
                ST_MakePoint(ra, dec)::geography,
                %s,
                false
            )
            ORDER BY ST_Distance(
                ST_MakePoint(%s, %s)::geography,
                ST_MakePoint(ra, dec)::geography,
                false
            ), pgc
            LIMIT %s OFFSET %s
            """,
            params=[ra, dec, radius_m, ra, dec, limit, offset],
        )
        return [int(row["pgc"]) for row in rows]

    def find_pgcs_unfiltered(self, limit: int, offset: int) -> list[int]:
        rows = self._storage.query(
            """
            SELECT id
            FROM common.pgc
            ORDER BY id
            LIMIT %s OFFSET %s
            """,
            params=[limit, offset],
        )
        return [int(row["id"]) for row in rows]

    def list_reddening_systems(self, r_v: str = "3.1") -> list[repo_model.ReddeningPhotometricSystem]:
        rows = self._storage.query(
            """
            SELECT DISTINCT s.id, s.description
            FROM photometry.reddening r
            JOIN photometry.systems s ON s.id = r.photsys
            WHERE r.r_v = %s::photometry.r_v_type
            ORDER BY s.id
            """,
            params=[r_v],
        )
        return [
            repo_model.ReddeningPhotometricSystem(
                id=row["id"],
                description=row["description"],
            )
            for row in rows
        ]

    def list_reddening(self, photsys: str, r_v: str = "3.1") -> list[repo_model.ReddeningCoefficient]:
        rows = self._storage.query(
            """
            SELECT filter, lambda_eff, a_ebv
            FROM photometry.reddening
            WHERE photsys = %s AND r_v = %s::photometry.r_v_type
            ORDER BY lambda_eff
            """,
            params=[photsys, r_v],
        )
        return [
            repo_model.ReddeningCoefficient(
                filter=row["filter"],
                lambda_eff=float(row["lambda_eff"]),
                a_ebv=float(row["a_ebv"]),
            )
            for row in rows
        ]

    def query_with_metadata(
        self,
        query: str,
        max_rows: int,
        *,
        timeout_seconds: float = _TAP_SYNC_QUERY_TIMEOUT_SECONDS,
    ) -> repo_model.QueryWithMetadataResult:
        stripped = query.strip().rstrip(";")
        wrapped = f"SELECT * FROM ({stripped}\n) AS _tap_sync\nLIMIT {max_rows}"
        dict_rows: list[dict[str, Any]] = self._storage.query(
            wrapped,
            timeout_seconds=timeout_seconds,
            read_only=True,
        )
        if not dict_rows:
            return repo_model.QueryWithMetadataResult(columns=[], rows=[])
        col_names = list(dict_rows[0].keys())
        columns = [
            repo_model.QueryColumnMetadata(column_name=name, sample_value=_infer_column_sample(name, dict_rows))
            for name in col_names
        ]
        result_rows = [[row[name] for name in col_names] for row in dict_rows]
        return repo_model.QueryWithMetadataResult(columns=columns, rows=result_rows)

    def get_table_metadata(self, schema: str, table: str) -> postgres.TableInfo:
        return postgres.get_table_metadata(self._storage, schema, table)

    def list_tables_with_columns(
        self,
        schemas: Sequence[str],
        *,
        include_columns: bool,
    ) -> list[postgres.TableInfo]:
        if not schemas:
            return []

        table_rows = self._storage.query(
            """
            SELECT schema_name, table_name, param
            FROM meta.table_info
            WHERE schema_name = ANY(%s)
            ORDER BY schema_name, table_name
            """,
            params=[list(schemas)],
        )
        result: list[postgres.TableInfo] = []
        for row in table_rows:
            schema_name = row["schema_name"]
            table_name = row["table_name"]
            if include_columns:
                result.append(self.get_table_metadata(schema_name, table_name))
            else:
                result.append(
                    postgres.TableInfo(
                        schema=schema_name,
                        name=table_name,
                        description=_description_from_param(row.get("param")),
                        columns={},
                        primary_keys=set(),
                    )
                )
        return result

    def query_catalogs(
        self,
        raw_catalogs: list[layer2.Catalog],
        pgcs: list[int],
    ) -> list[model.Layer2Object]:
        if not raw_catalogs or not pgcs:
            return []

        one_to_one = [c for c in raw_catalogs if c in _ONE_TO_ONE_CATALOGS]
        one_to_many = [c for c in raw_catalogs if c in _ONE_TO_MANY_CATALOGS]

        errgr = concurrency.ErrorGroup()
        one_to_one_task: concurrency.TaskResult[_OneToOneMaps] | None = None
        additional_designations_task: concurrency.TaskResult[dict[int, model.AdditionalDesignationsCatalog]] | None = (
            None
        )
        notes_task: concurrency.TaskResult[dict[int, model.NotesCatalog]] | None = None
        photometry_task: concurrency.TaskResult[dict[int, model.PhotometryTotalCatalog]] | None = None
        corrected_photometry_task: concurrency.TaskResult[dict[int, model.PhotometryTotalCatalog]] | None = None

        if one_to_one:
            one_to_one_task = errgr.run(self._query_one_to_one_catalogs, one_to_one, pgcs)
        if layer2.Catalog.ADDITIONAL_DESIGNATIONS in one_to_many:
            additional_designations_task = errgr.run(self._query_additional_designations, pgcs)
        if layer2.Catalog.NOTE in one_to_many:
            notes_task = errgr.run(self._query_notes, pgcs)
        if layer2.Catalog.PHOTOMETRY in one_to_many:
            photometry_task = errgr.run(self._query_band_photometry, "photometry", pgcs)
            corrected_photometry_task = errgr.run(self._query_band_photometry, "corrected_photometry", pgcs)
        corrected_cz_task: concurrency.TaskResult[dict[int, dict[str, model.Velocity]]] | None = None
        distance_task: concurrency.TaskResult[dict[int, model.DistanceCatalog]] | None = None
        if layer2.Catalog.CORRECTED_CZ in one_to_many:
            corrected_cz_task = errgr.run(self._query_corrected_cz, pgcs)
        if layer2.Catalog.DISTANCE in one_to_many:
            distance_task = errgr.run(self._query_distance, pgcs)

        errgr.wait()

        one_to_one_maps = one_to_one_task.result() if one_to_one_task is not None else _OneToOneMaps.empty()
        additional_designations_map = (
            additional_designations_task.result() if additional_designations_task is not None else {}
        )
        notes_map = notes_task.result() if notes_task is not None else {}
        photometry_map = photometry_task.result() if photometry_task is not None else {}
        corrected_photometry_map = corrected_photometry_task.result() if corrected_photometry_task is not None else {}
        corrected_cz_map = corrected_cz_task.result() if corrected_cz_task is not None else {}
        distance_map = distance_task.result() if distance_task is not None else {}

        return [
            _layer2_object_from_maps(
                pgc,
                raw_catalogs,
                additional_designations_map,
                one_to_one_maps.objects,
                one_to_one_maps.redshift,
                one_to_one_maps.morphology,
                one_to_one_maps.geometry,
                notes_map,
                photometry_map,
                corrected_photometry_map,
                corrected_cz_map,
                distance_map,
            )
            for pgc in pgcs
        ]

    def _query_one_to_one_catalogs(
        self,
        raw_catalogs: list[layer2.Catalog],
        pgcs: list[int],
    ) -> "_OneToOneMaps":
        columns: list[str] = ["t.pgc"]
        join_parts: list[str] = []

        for catalog in raw_catalogs:
            object_cls = layer2.get_catalog_object_type(catalog)
            table_name = object_cls.table()
            join_parts.append(f"LEFT JOIN {table_name} USING (pgc)")
            for column in object_cls.keys():
                columns.append(f'{table_name}.{column} AS "{catalog.value}|{column}"')
            columns.append(
                f'CASE WHEN {table_name}.pgc IS NOT NULL THEN true ELSE false END AS "{catalog.value}|_present"'
            )

        query = f"""
            SELECT {", ".join(columns)}
            FROM unnest(%s::int[]) WITH ORDINALITY AS t(pgc, ord)
            {" ".join(join_parts)}
            ORDER BY t.ord
        """
        rows = self._storage.query(query, params=[pgcs])
        return _parse_one_to_one_rows(rows, raw_catalogs)

    def _query_additional_designations(self, pgcs: list[int]) -> dict[int, model.AdditionalDesignationsCatalog]:
        if not pgcs:
            return {}
        rows = self._storage.query(
            "SELECT pgc, design, code, year, author, title FROM layer2.designations "
            "WHERE pgc = ANY(%s) ORDER BY pgc, design",
            params=[pgcs],
        )
        result: dict[int, list[model.AdditionalDesignation]] = {}
        for row in rows:
            pgc = int(row["pgc"])
            ad = model.AdditionalDesignation(
                name=str(row["design"]) if row.get("design") is not None else "",
                source=_source_from_row(row),
            )
            result.setdefault(pgc, []).append(ad)
        return {pgc: model.AdditionalDesignationsCatalog(names=names) for pgc, names in result.items()}

    def _query_notes(self, pgcs: list[int]) -> dict[int, model.NotesCatalog]:
        if not pgcs:
            return {}
        rows = self._storage.query(
            "SELECT pgc, note, code, year, author, title FROM layer2.notes WHERE pgc = ANY(%s) ORDER BY pgc",
            params=[pgcs],
        )
        result: dict[int, list[model.NoteEntry]] = {}
        for row in rows:
            pgc = int(row["pgc"])
            note = model.NoteEntry(
                note=str(row["note"]) if row.get("note") is not None else "",
                source=_source_from_row(row),
            )
            result.setdefault(pgc, []).append(note)
        return {pgc: model.NotesCatalog(notes=notes) for pgc, notes in result.items()}

    def _query_corrected_cz(self, pgcs: list[int]) -> dict[int, dict[str, model.Velocity]]:
        if not pgcs:
            return {}
        rows = self._storage.query(
            "SELECT pgc, apex, v, e_v FROM layer2.corrected_cz WHERE pgc = ANY(%s) ORDER BY pgc, apex",
            params=[pgcs],
        )
        result: dict[int, dict[str, model.Velocity]] = {}
        for row in rows:
            pgc = int(row["pgc"])
            result.setdefault(pgc, {})[str(row["apex"])] = model.Velocity(v=float(row["v"]), e_v=float(row["e_v"]))
        return result

    def _query_distance(self, pgcs: list[int]) -> dict[int, model.DistanceCatalog]:
        if not pgcs:
            return {}
        rows = self._storage.query(
            """
            SELECT d.pgc, d.method, m.indicator::text AS indicator, d.d, d.e_d
            FROM layer2.distance AS d
            JOIN distance.methods AS m ON m.id = d.method
            WHERE d.pgc = ANY(%s)
            ORDER BY d.pgc, (m.indicator = 'redshift'), d.method
            """,
            params=[pgcs],
        )
        result: dict[int, list[model.DistanceMeasurement]] = {}
        for row in rows:
            pgc = int(row["pgc"])
            result.setdefault(pgc, []).append(
                model.DistanceMeasurement(
                    method=str(row["method"]),
                    indicator=str(row["indicator"]),
                    d=float(row["d"]),
                    e_d=float(row["e_d"]),
                )
            )
        return {pgc: model.DistanceCatalog(measurements=measurements) for pgc, measurements in result.items()}

    def _query_band_photometry(self, relation: str, pgcs: list[int]) -> dict[int, model.PhotometryTotalCatalog]:
        if relation not in {"photometry", "corrected_photometry"}:
            raise ValueError(f"Unknown photometry relation: {relation}")
        if not pgcs:
            return {}
        rows = self._storage.query(
            f"""
            SELECT p.pgc, p.band, p.mag, p.e_mag, cb.magsys, b.waveref AS wavelength,
                   b.photsys, b.name AS filter
            FROM layer2.{relation} AS p
              JOIN photometry.calib_bands AS cb ON p.band = cb.id
              JOIN photometry.bands AS b ON cb.band = b.id
            WHERE p.pgc = ANY(%s)
            ORDER BY p.pgc, b.waveref
            """,
            params=[pgcs],
        )
        result: dict[int, list[model.PhotometryTotalMeasurement]] = {}
        for row in rows:
            pgc = int(row["pgc"])
            measurement = model.PhotometryTotalMeasurement(
                band=str(row["band"]),
                magsys=str(row["magsys"]) if row.get("magsys") is not None else None,
                wavelength=float(row["wavelength"]),
                mag=float(row["mag"]),
                e_mag=float(row["e_mag"]) if row.get("e_mag") is not None else None,
                photsys=str(row["photsys"]),
                filter=str(row["filter"]),
            )
            result.setdefault(pgc, []).append(measurement)
        return {pgc: model.PhotometryTotalCatalog(measurements=measurements) for pgc, measurements in result.items()}


@final
class _OneToOneMaps:
    def __init__(
        self,
        objects: dict[int, model.ObjectsCatalog],
        redshift: dict[int, model.RedshiftCatalog],
        morphology: dict[int, model.MorphologyCatalog],
        geometry: dict[int, model.GeometryCatalog],
    ) -> None:
        self.objects = objects
        self.redshift = redshift
        self.morphology = morphology
        self.geometry = geometry

    @classmethod
    def empty(cls) -> "_OneToOneMaps":
        return cls({}, {}, {}, {})


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _parse_one_to_one_rows(
    rows: list[Mapping[str, Any]],
    raw_catalogs: list[layer2.Catalog],
) -> _OneToOneMaps:
    objects: dict[int, model.ObjectsCatalog] = {}
    redshift: dict[int, model.RedshiftCatalog] = {}
    morphology: dict[int, model.MorphologyCatalog] = {}
    geometry: dict[int, model.GeometryCatalog] = {}

    for row in rows:
        pgc = int(row["pgc"])
        data_by_catalog: dict[layer2.Catalog, dict[str, Any]] = {}
        presence: dict[layer2.Catalog, bool] = {}

        for key, value in row.items():
            if key == "pgc":
                continue
            catalog_name, column = key.split("|", 1)
            catalog = layer2.Catalog(catalog_name)
            if column == "_present":
                presence[catalog] = bool(value)
            else:
                data_by_catalog.setdefault(catalog, {})[column] = value

        for catalog in raw_catalogs:
            if not presence.get(catalog, False):
                continue
            data = data_by_catalog.get(catalog, {})
            if catalog == layer2.Catalog.OBJECTS:
                objects[pgc] = model.ObjectsCatalog(
                    name=str(data["name"]),
                    objtype=str(data["objtype"]) if data.get("objtype") is not None else None,
                    ra=_optional_float(data.get("ra")),
                    e_ra=_optional_float(data.get("e_ra")),
                    dec=_optional_float(data.get("dec")),
                    e_dec=_optional_float(data.get("e_dec")),
                    galactic_l=_optional_float(data.get("l")),
                    galactic_b=_optional_float(data.get("b")),
                    sgl=_optional_float(data.get("sgl")),
                    sgb=_optional_float(data.get("sgb")),
                    ebv=_optional_float(data.get("ebv")),
                )
            elif catalog == layer2.Catalog.REDSHIFT:
                if data.get("cz") is not None and data.get("e_cz") is not None:
                    redshift[pgc] = model.RedshiftCatalog(cz=float(data["cz"]), e_cz=float(data["e_cz"]))
            elif catalog == layer2.Catalog.MORPHOLOGY:
                if data.get("t") is not None:
                    em = data.get("em")
                    ep = data.get("ep")
                    morphology[pgc] = model.MorphologyCatalog(
                        t=float(data["t"]),
                        em=None if em is None else float(em),
                        ep=None if ep is None else float(ep),
                    )
            elif catalog == layer2.Catalog.GEOMETRY:
                a25 = _optional_float(data.get("a25"))
                a_re = _optional_float(data.get("a_re"))
                if a25 is not None or a_re is not None:
                    geometry[pgc] = model.GeometryCatalog(
                        a25=a25,
                        b25=_optional_float(data.get("b25")),
                        pa25=_optional_float(data.get("pa25")),
                        a_re=a_re,
                        b_re=_optional_float(data.get("b_re")),
                        pa_re=_optional_float(data.get("pa_re")),
                    )

    return _OneToOneMaps(objects, redshift, morphology, geometry)


def _layer2_object_from_maps(
    pgc: int,
    raw_catalogs: list[layer2.Catalog],
    additional_designations_map: dict[int, model.AdditionalDesignationsCatalog],
    objects_map: dict[int, model.ObjectsCatalog],
    redshift_map: dict[int, model.RedshiftCatalog],
    morphology_map: dict[int, model.MorphologyCatalog],
    geometry_map: dict[int, model.GeometryCatalog],
    notes_map: dict[int, model.NotesCatalog],
    photometry_map: dict[int, model.PhotometryTotalCatalog],
    corrected_photometry_map: dict[int, model.PhotometryTotalCatalog],
    corrected_cz_map: dict[int, dict[str, model.Velocity]],
    distance_map: dict[int, model.DistanceCatalog],
) -> model.Layer2Object:
    additional_designations = (
        additional_designations_map.get(pgc) if layer2.Catalog.ADDITIONAL_DESIGNATIONS in raw_catalogs else None
    )
    objects = objects_map.get(pgc) if layer2.Catalog.OBJECTS in raw_catalogs else None
    redshift = redshift_map.get(pgc) if layer2.Catalog.REDSHIFT in raw_catalogs else None
    morphology = morphology_map.get(pgc) if layer2.Catalog.MORPHOLOGY in raw_catalogs else None
    geometry = geometry_map.get(pgc) if layer2.Catalog.GEOMETRY in raw_catalogs else None
    notes = notes_map.get(pgc) if layer2.Catalog.NOTE in raw_catalogs else None
    photometry = photometry_map.get(pgc) if layer2.Catalog.PHOTOMETRY in raw_catalogs else None
    corrected_photometry = corrected_photometry_map.get(pgc) if layer2.Catalog.PHOTOMETRY in raw_catalogs else None
    corrected_cz = corrected_cz_map.get(pgc) if layer2.Catalog.CORRECTED_CZ in raw_catalogs else None
    distance = distance_map.get(pgc) if layer2.Catalog.DISTANCE in raw_catalogs else None

    return model.Layer2Object(
        pgc=pgc,
        catalogs=model.Catalogs(
            additional_designations=additional_designations,
            objects=objects,
            redshift=redshift,
            morphology=morphology,
            geometry=geometry,
            notes=notes,
            photometry=photometry,
            corrected_photometry=corrected_photometry,
            corrected_cz=corrected_cz,
            distance=distance,
        ),
    )


def _source_from_row(row: Mapping[str, Any]) -> model.Source:
    author_val = row.get("author")
    authors = author_val if isinstance(author_val, list) else [str(author_val)] if author_val is not None else []
    return model.Source(
        bibcode=str(row["code"]) if row.get("code") is not None else "",
        title=str(row["title"]) if row.get("title") is not None else "",
        authors=authors,
        year=int(row["year"]) if row.get("year") is not None else 0,
    )
