import contextlib
import contextvars
import datetime
import json
from collections.abc import Callable, Generator, Iterator, Sequence
from concurrent import futures
from typing import Any, LiteralString, final

import numpy as np
import psycopg
import structlog
from astropy import table
from astropy import units as u
from psycopg import rows, sql

from app.catalogs import layer0, layer1, layer2, table_statistics
from app.lib import concurrency
from app.lib.crossmatch import data as crossmatch_data
from app.lib.crossmatch import query as crossmatch_query
from app.lib.crossmatch import selection as crossmatch_selection
from app.lib.crossmatch.models import ParameterMatches
from app.lib.crossmatch.query import filtered_record_count, filtered_record_sample, filtered_tablesample
from app.lib.physics import photometry as phys
from app.lib.storage import enums, mapping, postgres
from app.tasks.submit_crossmatch import submit as crossmatch_submit
from app.tasks.submit_crossmatch_manual import submit as crossmatch_submit_manual
from app.tasks.submit_crossmatch_v2 import submit as crossmatch_submit_v2

BULK_NEW_RECORDS_PGC_THRESHOLD = 2_000

_TABLESAMPLE_MIN_ROWS_PER_LIMIT = 100
_TABLESAMPLE_OVERSAMPLING = 3
_TABLESAMPLE_RETRY_FACTOR = 4
_TABLESAMPLE_MIN_SCANNED = 200
_TABLESAMPLE_RATE_START_PERCENT = 1.0
_CROSSMATCH_INPUT_STREAMS = 4
_CROSSMATCH_INPUT_MIN_CHUNK = 100
_BULK_WORK_MEM = "128MB"
_BULK_PARALLEL_WORKERS = 3
_DATATYPE_DTYPE = f"U{max(len(member.value) for member in enums.DataType)}"
_A_EBV_BY_BAND: dict[tuple[str, str], float] = {
    (photsys, filt): a_ebv for photsys, filt, _lambda_eff, a_ebv in phys.F99_REDDENING_COEFFICIENTS
}


def _optional_floats(values: list[Any]) -> np.ndarray:
    return np.fromiter(
        (np.nan if value is None else float(value) for value in values),
        dtype=np.float64,
        count=len(values),
    )


def _iter_pgc_list(pgcs: list[int], batch_size: int) -> Iterator[tuple[int, list[int]]]:
    offset = 0
    for start in range(0, len(pgcs), batch_size):
        batch = pgcs[start : start + batch_size]
        yield offset, batch
        offset = batch[-1]


def _empty_distance_records(mag_unit: u.UnitBase) -> table.QTable:
    empty = np.array([], dtype=np.float64)
    return table.QTable(
        {
            "pgc": np.array([], dtype=np.int64),
            "method_id": np.array([], dtype=str),
            "modulus": u.Quantity(empty, mag_unit),
            "em_modulus": u.Quantity(empty, mag_unit),
            "ep_modulus": u.Quantity(empty, mag_unit),
            "datatype": np.array([], dtype=_DATATYPE_DTYPE),
        }
    )


def _empty_cf4pp_inputs(
    ra_unit: u.UnitBase,
    dec_unit: u.UnitBase,
    cz_unit: u.UnitBase,
    e_cz_unit: u.UnitBase,
) -> table.QTable:
    empty = np.array([], dtype=np.float64)
    return table.QTable(
        {
            "pgc": np.array([], dtype=np.int64),
            "ra": u.Quantity(empty, ra_unit),
            "dec": u.Quantity(empty, dec_unit),
            "cz": u.Quantity(empty, cz_unit),
            "e_cz": u.Quantity(empty, e_cz_unit),
        }
    )


_TABLES_JOIN = "JOIN layer0.tables AS t ON o.table_id = t.id"
_GEOMETRY_SELECT_COLUMNS = """
l1.a, l1.e_a, l1.b, l1.e_b, l1.pa, l1.e_pa, bands.id AS band, bands.waveref, t.datatype,
CASE WHEN l1.method = 'isophotal' THEN 'd25' ELSE 're' END AS kind
"""
_GEOMETRY_EXTRA_JOINS = """
JOIN layer0.tables AS t ON o.table_id = t.id
JOIN photometry.calib_bands AS cb ON cb.id = l1.band
JOIN photometry.bands AS bands ON bands.id = cb.band
  AND bands.waveref < 15000
  AND l1.a IS NOT NULL AND l1.b IS NOT NULL AND l1.pa IS NOT NULL
  AND (
    (l1.method = 'isophotal' AND l1.isophote BETWEEN 24.9 AND 25.1)
    OR l1.level = 50
  )
"""
_GEOMETRY_COPY_TYPES = (
    "int4",
    "float4",
    "float4",
    "float4",
    "float4",
    "float4",
    "float4",
    "text",
    "float4",
    "common.datatype",
    "text",
)

_MIN_MAX_TYPES = frozenset(
    {
        mapping.TYPE_INTEGER,
        mapping.TYPE_BIGINT,
        mapping.TYPE_DOUBLE_PRECISION,
        mapping.TYPE_TIMESTAMP,
        mapping.TYPE_TEXT,
        mapping.TYPE_BOOLEAN,
    }
)


@final
class CrossmatchSource:
    def __init__(self, cursor: psycopg.ServerCursor) -> None:
        self._cursor = cursor

    def fetch(self, size: int) -> list[dict[str, Any]]:
        return self._cursor.fetchmany(size)


@final
class Repository(postgres.TransactionalPGRepository):
    def __init__(self, storage: postgres.PgStorage, logger: structlog.stdlib.BoundLogger) -> None:
        self._logger = logger
        super().__init__(storage)

    def get_last_update_time(self, catalog: layer2.Catalog) -> datetime.datetime:
        return self._storage.query_one("SELECT dt FROM layer2.last_update WHERE catalog = %s", params=[catalog.value])[
            "dt"
        ]

    def update_last_update_time(self, dt: datetime.datetime, catalog: layer2.Catalog) -> None:
        self._storage.exec(
            "UPDATE layer2.last_update SET dt = %s WHERE catalog = %s",
            params=[dt, catalog.value],
        )

    def get_database_time(self) -> datetime.datetime:
        return self._storage.query_one("SELECT clock_timestamp() AS dt")["dt"]

    def prune_pgc_changes(self) -> None:
        self._storage.exec("DELETE FROM common.pgc_changes WHERE changed_at < (SELECT min(dt) FROM layer2.last_update)")

    def get_orphaned_pgcs(self, raw_catalogs: list[layer2.Catalog]) -> dict[str, list[int]]:
        result: dict[str, list[int]] = {}
        if not raw_catalogs:
            return result

        def _fetch_all(conn: psycopg.Connection[Any]) -> None:
            with conn.transaction():
                # Multi-million-row layer2/layer1 anti-joins must hash sequentially rather than
                # nested-loop index scan by record_id, while staying within the 2 GB /dev/shm limit.
                conn.execute("SET LOCAL enable_nestloop = off")
                conn.execute(sql.SQL("SET LOCAL work_mem = {}").format(sql.Literal(_BULK_WORK_MEM)))
                conn.execute(
                    sql.SQL("SET LOCAL max_parallel_workers_per_gather = {}").format(
                        sql.Literal(_BULK_PARALLEL_WORKERS)
                    )
                )
                conn.execute("SET LOCAL jit = off")
                for catalog in raw_catalogs:
                    object_cls = layer2.get_catalog_object_type(catalog)
                    layer2_table = object_cls.table()
                    l2_schema, l2_name = layer2_table.split(".", maxsplit=1)
                    missing_sources: list[sql.Composed] = []
                    for source in object_cls.sources():
                        l1_table = layer1.get_catalog_object_type(source).layer1_table()
                        l1_schema, l1_name = l1_table.split(".", maxsplit=1)
                        missing_sources.append(
                            sql.SQL(
                                """
                                NOT EXISTS (
                                    SELECT 1
                                    FROM layer0.records r
                                    INNER JOIN {} l1 ON l1.record_id = r.id
                                    WHERE r.pgc = l2.pgc
                                )
                                """
                            ).format(sql.Identifier(l1_schema, l1_name))
                        )
                    query = sql.SQL("SELECT DISTINCT l2.pgc FROM {} AS l2 WHERE {}").format(
                        sql.Identifier(l2_schema, l2_name),
                        sql.SQL(" AND ").join(missing_sources),
                    )
                    with conn.cursor(row_factory=rows.tuple_row) as cur:
                        cur.execute(query)
                        result[layer2_table] = [int(row[0]) for row in cur.fetchall()]

        thread_conn = self._storage.get_thread_conn()
        if thread_conn is not None:
            _fetch_all(thread_conn)
        else:
            with self._storage.get_pool().connection() as conn:
                _fetch_all(conn)
        return result

    def remove_pgcs(self, raw_catalogs: list[layer2.Catalog], pgcs: list[int]) -> None:
        if not pgcs:
            return

        for catalog in raw_catalogs:
            object_cls = layer2.get_catalog_object_type(catalog)
            layer2_table = object_cls.table()
            query = f"DELETE FROM {layer2_table} WHERE pgc = ANY(%s)"
            self._storage.exec(query, params=[pgcs])
            if catalog is layer2.Catalog.REDSHIFT:
                self._storage.exec("DELETE FROM layer2.corrected_cz WHERE pgc = ANY(%s)", params=[pgcs])

    def save(self, table_name: str, data: table.QTable, *, delete_pgcs: list[int] | None = None) -> None:
        if len(data) == 0 and not delete_pgcs:
            return

        schema, relation = table_name.split(".", maxsplit=1)
        table_ident = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(relation))
        prepared: tuple[sql.Composed, sql.Composed, list[int], list[list[Any]]] | None = None
        if len(data) > 0:
            table_info = self.get_table_metadata(schema, relation)
            column_units = {name: col.unit for name, col in table_info.columns.items() if col.unit}
            pk_columns = [name for name in table_info.columns if name in table_info.primary_keys] or ["pgc"]

            work = table.QTable(data, copy=True)
            columns = [name for name in work.colnames if name != "pgc"]
            for col in columns:
                target_unit = column_units.get(col)
                if target_unit is not None and work[col].unit is not None:
                    work[col] = work[col].to(u.Unit(target_unit))

            all_columns = ["pgc", *columns]
            column_idents = sql.SQL(", ").join(sql.Identifier(c) for c in all_columns)
            on_conflict = sql.SQL(", ").join(
                sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(c), sql.Identifier(c)) for c in all_columns
            )
            conflict_target = sql.SQL(", ").join(sql.Identifier(c) for c in pk_columns)
            insert_sql = sql.SQL(
                "INSERT INTO {} ({}) SELECT {} FROM save_staging ON CONFLICT ({}) DO UPDATE SET {}"
            ).format(table_ident, column_idents, column_idents, conflict_target, on_conflict)
            prepared = (
                column_idents,
                insert_sql,
                [int(pgc) for pgc in work["pgc"]],
                [_column_as_list(work[col]) for col in columns],
            )

        with self.with_tx():
            if delete_pgcs:
                self._storage.exec(
                    sql.SQL("DELETE FROM {} WHERE pgc = ANY(%s)").format(table_ident),
                    params=[delete_pgcs],
                )
            if prepared is None:
                return

            column_idents, insert_sql, pgcs, col_values = prepared
            with self._storage.get_connection().cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE TEMP TABLE save_staging (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP").format(
                        table_ident
                    )
                )
                with cur.copy(sql.SQL("COPY save_staging ({}) FROM STDIN").format(column_idents)) as copy:
                    for i, pgc in enumerate(pgcs):
                        copy.write_row((pgc, *[vals[i] for vals in col_values]))
                cur.execute(insert_sql)

    def get_new_nature_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        rows = self._query_new_pgc_records("nature.data", "l1.type_name", dt, limit, offset)
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "type_name": [r["type_name"] for r in rows],
            }
        )

    def get_new_icrs_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        rows = self._query_new_pgc_records(
            "icrs.data",
            "l1.ra, l1.e_ra, l1.dec, l1.e_dec, t.datatype",
            dt,
            limit,
            offset,
            extra_joins="JOIN layer0.tables AS t ON o.table_id = t.id",
        )
        icrs_table = layer1.get_catalog_object_type(layer1.Catalog.ICRS).layer1_table()
        icrs_schema, icrs_name = icrs_table.split(".", maxsplit=1)
        icrs_info = self.get_table_metadata(icrs_schema, icrs_name)
        units = {name: col.unit for name, col in icrs_info.columns.items() if col.unit}
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "ra": u.Quantity([float(r["ra"]) for r in rows], u.Unit(units["ra"])),
                "e_ra": u.Quantity([float(r["e_ra"]) for r in rows], u.Unit(units["e_ra"])),
                "dec": u.Quantity([float(r["dec"]) for r in rows], u.Unit(units["dec"])),
                "e_dec": u.Quantity([float(r["e_dec"]) for r in rows], u.Unit(units["e_dec"])),
                "datatype": [r["datatype"].value for r in rows],
            }
        )

    def _redshift_units(self) -> tuple[u.UnitBase, u.UnitBase]:
        redshift_table = layer1.get_catalog_object_type(layer1.Catalog.REDSHIFT).layer1_table()
        redshift_schema, redshift_name = redshift_table.split(".", maxsplit=1)
        redshift_info = self.get_table_metadata(redshift_schema, redshift_name)
        units = {name: col.unit for name, col in redshift_info.columns.items() if col.unit}
        return u.Unit(units["cz"]), u.Unit(units["e_cz"])

    def get_new_redshift_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        rows = self._query_new_pgc_records(
            "cz.data",
            "l1.cz, l1.e_cz, t.datatype",
            dt,
            limit,
            offset,
            extra_joins=_TABLES_JOIN,
        )
        cz_unit, e_cz_unit = self._redshift_units()
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "cz": u.Quantity([float(r["cz"]) for r in rows], cz_unit),
                "e_cz": u.Quantity(_optional_floats([r["e_cz"] for r in rows]), e_cz_unit),
                "datatype": [r["datatype"].value for r in rows],
            }
        )

    def iter_new_redshift_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
    ) -> Iterator[tuple[int, table.QTable]]:
        cz_unit, e_cz_unit = self._redshift_units()

        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            cz_vals, e_cz_vals, datatypes = cols
            return table.QTable(
                {
                    "pgc": np.asarray(pgcs, dtype=np.int64),
                    "cz": u.Quantity(np.asarray(cz_vals, dtype=np.float64), cz_unit, copy=False),
                    "e_cz": u.Quantity(_optional_floats(e_cz_vals), e_cz_unit, copy=False),
                    "datatype": np.fromiter((d.value for d in datatypes), dtype=_DATATYPE_DTYPE, count=len(pgcs)),
                },
                copy=False,
            )

        return self._iter_new_pgc_batches(
            "cz.data",
            "l1.cz, l1.e_cz, t.datatype",
            ("int4", "float4", "float4", "common.datatype"),
            _build,
            dt,
            batch_size,
            extra_joins=_TABLES_JOIN,
        )

    def get_new_morphology_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        morphology_table = layer1.get_catalog_object_type(layer1.Catalog.MORPHOLOGY__T).layer1_table()
        rows = self._query_new_pgc_records(
            morphology_table,
            "l1.value AS t, l1.em_value AS em, l1.ep_value AS ep, t.datatype",
            dt,
            limit,
            offset,
            extra_joins=_TABLES_JOIN,
        )
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "t": [float(r["t"]) for r in rows],
                "em": [None if r["em"] is None else float(r["em"]) for r in rows],
                "ep": [None if r["ep"] is None else float(r["ep"]) for r in rows],
                "datatype": [r["datatype"].value for r in rows],
            }
        )

    def iter_new_morphology_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
    ) -> Iterator[tuple[int, table.QTable]]:
        morphology_table = layer1.get_catalog_object_type(layer1.Catalog.MORPHOLOGY__T).layer1_table()

        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            ts, ems, eps, datatypes = cols
            return table.QTable(
                {
                    "pgc": np.asarray(pgcs, dtype=np.int64),
                    "t": np.asarray(ts, dtype=np.float64),
                    "em": [None if v is None else float(v) for v in ems],
                    "ep": [None if v is None else float(v) for v in eps],
                    "datatype": np.fromiter((d.value for d in datatypes), dtype=_DATATYPE_DTYPE, count=len(pgcs)),
                },
                copy=False,
            )

        return self._iter_new_pgc_batches(
            morphology_table,
            "l1.value, l1.em_value, l1.ep_value, t.datatype",
            ("int4", "float4", "float4", "float4", "common.datatype"),
            _build,
            dt,
            batch_size,
            extra_joins=_TABLES_JOIN,
        )

    def _geometry_units(self) -> dict[str, u.UnitBase]:
        geometry_table = layer1.get_catalog_object_type(layer1.Catalog.GEOMETRY).layer1_table()
        schema, name = geometry_table.split(".", maxsplit=1)
        info = self.get_table_metadata(schema, name)
        return {col: u.Unit(meta.unit) for col, meta in info.columns.items() if meta.unit}

    def get_new_geometry_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        geometry_table = layer1.get_catalog_object_type(layer1.Catalog.GEOMETRY).layer1_table()
        rows = self._query_new_pgc_records(
            geometry_table,
            _GEOMETRY_SELECT_COLUMNS,
            dt,
            limit,
            offset,
            extra_joins=_GEOMETRY_EXTRA_JOINS,
        )
        units = self._geometry_units()
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "a": u.Quantity([float(r["a"]) for r in rows], units["a"]),
                "e_a": u.Quantity(_optional_floats([r["e_a"] for r in rows]), units["e_a"]),
                "b": u.Quantity([float(r["b"]) for r in rows], units["b"]),
                "e_b": u.Quantity(_optional_floats([r["e_b"] for r in rows]), units["e_b"]),
                "pa": u.Quantity([float(r["pa"]) for r in rows], units["pa"]),
                "e_pa": u.Quantity(_optional_floats([r["e_pa"] for r in rows]), units["e_pa"]),
                "band": [str(r["band"]) for r in rows],
                "waveref": [float(r["waveref"]) for r in rows],
                "datatype": [r["datatype"].value for r in rows],
                "kind": [str(r["kind"]) for r in rows],
            }
        )

    def iter_new_geometry_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
    ) -> Iterator[tuple[int, table.QTable]]:
        geometry_table = layer1.get_catalog_object_type(layer1.Catalog.GEOMETRY).layer1_table()
        units = self._geometry_units()

        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            a_vals, e_a_vals, b_vals, e_b_vals, pa_vals, e_pa_vals, bands, waverefs, datatypes, kinds = cols
            return table.QTable(
                {
                    "pgc": np.asarray(pgcs, dtype=np.int64),
                    "a": u.Quantity(np.asarray(a_vals, dtype=np.float64), units["a"], copy=False),
                    "e_a": u.Quantity(_optional_floats(e_a_vals), units["e_a"], copy=False),
                    "b": u.Quantity(np.asarray(b_vals, dtype=np.float64), units["b"], copy=False),
                    "e_b": u.Quantity(_optional_floats(e_b_vals), units["e_b"], copy=False),
                    "pa": u.Quantity(np.asarray(pa_vals, dtype=np.float64), units["pa"], copy=False),
                    "e_pa": u.Quantity(_optional_floats(e_pa_vals), units["e_pa"], copy=False),
                    "band": np.asarray(bands, dtype=str),
                    "waveref": np.asarray(waverefs, dtype=np.float64),
                    "datatype": np.fromiter((d.value for d in datatypes), dtype=_DATATYPE_DTYPE, count=len(pgcs)),
                    "kind": np.asarray(kinds, dtype=str),
                },
                copy=False,
            )

        return self._iter_new_pgc_batches(
            geometry_table,
            _GEOMETRY_SELECT_COLUMNS,
            _GEOMETRY_COPY_TYPES,
            _build,
            dt,
            batch_size,
            extra_joins=_GEOMETRY_EXTRA_JOINS,
        )

    def get_new_photometry_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        photometry_table = layer1.get_catalog_object_type(layer1.Catalog.PHOTOMETRY__TOTAL).layer1_table()
        rows = self._query_new_pgc_records(
            photometry_table,
            "l1.band, l1.mag, l1.e_mag, t.datatype",
            dt,
            limit,
            offset,
            extra_joins=_TABLES_JOIN,
        )
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "band": [str(r["band"]) for r in rows],
                "mag": [float(r["mag"]) for r in rows],
                "e_mag": [np.nan if r["e_mag"] is None else float(r["e_mag"]) for r in rows],
                "datatype": [r["datatype"].value for r in rows],
            }
        )

    def iter_new_photometry_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
    ) -> Iterator[tuple[int, table.QTable]]:
        photometry_table = layer1.get_catalog_object_type(layer1.Catalog.PHOTOMETRY__TOTAL).layer1_table()

        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            bands, mags, e_mags, datatypes = cols
            return table.QTable(
                {
                    "pgc": np.asarray(pgcs, dtype=np.int64),
                    "band": np.asarray(bands, dtype=str),
                    "mag": np.asarray(mags, dtype=np.float64),
                    "e_mag": np.fromiter(
                        (np.nan if v is None else float(v) for v in e_mags),
                        dtype=np.float64,
                        count=len(pgcs),
                    ),
                    "datatype": np.fromiter((d.value for d in datatypes), dtype=_DATATYPE_DTYPE, count=len(pgcs)),
                },
                copy=False,
            )

        return self._iter_new_pgc_batches(
            photometry_table,
            "l1.band, l1.mag, l1.e_mag, t.datatype",
            ("int4", "text", "float4", "float4", "common.datatype"),
            _build,
            dt,
            batch_size,
            extra_joins=_TABLES_JOIN,
        )

    def iter_distance_changed_pgc_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
        *,
        full_scan: bool = False,
    ) -> Iterator[tuple[int, list[int]]]:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        if full_scan:
            select_query = sql.SQL(
                """
                SELECT pgc
                FROM (
                    SELECT DISTINCT r.pgc AS pgc
                    FROM distance.data AS d
                    JOIN layer0.records AS r ON d.record_id = r.id
                    WHERE r.pgc IS NOT NULL
                    UNION
                    SELECT pgc FROM layer2.cz
                    UNION
                    SELECT pgc FROM layer2.distance
                ) AS changed
                ORDER BY pgc
                """
            )
            return self._iter_distinct_pgc_batches(select_query, [], batch_size, bulk=True)

        probed_pgcs = self._probe_changed_pgcs(dt, BULK_NEW_RECORDS_PGC_THRESHOLD + 1)
        if not probed_pgcs:
            return iter(())
        if len(probed_pgcs) <= BULK_NEW_RECORDS_PGC_THRESHOLD:
            return _iter_pgc_list(probed_pgcs, batch_size)

        select_query = sql.SQL(
            """
            SELECT DISTINCT pgc
            FROM common.pgc_changes
            WHERE changed_at > %s
            ORDER BY pgc
            """
        )
        return self._iter_distinct_pgc_batches(select_query, [dt], batch_size, bulk=True)

    def _distance_modulus_unit(self) -> u.UnitBase:
        data_units = {
            name: col.unit for name, col in self.get_table_metadata("distance", "data").columns.items() if col.unit
        }
        return u.Unit(data_units["modulus"])

    def get_distance_records_for_pgcs(self, pgcs: list[int]) -> table.QTable:
        mag_unit = self._distance_modulus_unit()
        if not pgcs:
            return _empty_distance_records(mag_unit)
        rows = self._storage.query(
            """
            SELECT o.pgc, cal.method_id, d.modulus, d.em_modulus, d.ep_modulus, t.datatype
            FROM distance.data AS d
            JOIN distance.calibrations AS cal ON d.calib_id = cal.id
            JOIN layer0.records AS o ON d.record_id = o.id
            JOIN layer0.tables AS t ON o.table_id = t.id
            WHERE o.pgc = ANY(%s)
            ORDER BY o.pgc, cal.method_id
            """,
            params=[pgcs],
        )
        if not rows:
            return _empty_distance_records(mag_unit)

        def _optional(value: object) -> float:
            return np.nan if value is None else float(value)

        return table.QTable(
            {
                "pgc": np.asarray([int(row["pgc"]) for row in rows], dtype=np.int64),
                "method_id": np.asarray([str(row["method_id"]) for row in rows], dtype=str),
                "modulus": u.Quantity([float(row["modulus"]) for row in rows], mag_unit),
                "em_modulus": u.Quantity([_optional(row["em_modulus"]) for row in rows], mag_unit),
                "ep_modulus": u.Quantity([_optional(row["ep_modulus"]) for row in rows], mag_unit),
                "datatype": np.fromiter(
                    (getattr(row["datatype"], "value", row["datatype"]) for row in rows),
                    dtype=_DATATYPE_DTYPE,
                    count=len(rows),
                ),
            },
            copy=False,
        )

    def get_cf4pp_inputs_for_pgcs(self, pgcs: list[int]) -> table.QTable:
        object_units = {
            name: col.unit for name, col in self.get_table_metadata("layer2", "objects").columns.items() if col.unit
        }
        cz_units = {name: col.unit for name, col in self.get_table_metadata("layer2", "cz").columns.items() if col.unit}
        ra_unit = u.Unit(object_units["ra"])
        dec_unit = u.Unit(object_units["dec"])
        cz_unit = u.Unit(cz_units["cz"])
        e_cz_unit = u.Unit(cz_units["e_cz"])
        if not pgcs:
            return _empty_cf4pp_inputs(ra_unit, dec_unit, cz_unit, e_cz_unit)
        rows = self._storage.query(
            """
            SELECT o.pgc, o.ra, o.dec, c.cz, c.e_cz
            FROM layer2.objects AS o
            JOIN layer2.cz AS c USING (pgc)
            WHERE o.pgc = ANY(%s)
              AND o.ra IS NOT NULL
              AND o.dec IS NOT NULL
              AND c.cz BETWEEN -4000 AND 20000
            ORDER BY o.pgc
            """,
            params=[pgcs],
        )
        if not rows:
            return _empty_cf4pp_inputs(ra_unit, dec_unit, cz_unit, e_cz_unit)
        return table.QTable(
            {
                "pgc": np.asarray([int(row["pgc"]) for row in rows], dtype=np.int64),
                "ra": u.Quantity([float(row["ra"]) for row in rows], ra_unit),
                "dec": u.Quantity([float(row["dec"]) for row in rows], dec_unit),
                "cz": u.Quantity([float(row["cz"]) for row in rows], cz_unit),
                "e_cz": u.Quantity([float(row["e_cz"]) for row in rows], e_cz_unit),
            },
            copy=False,
        )

    def _iter_distinct_pgc_batches(
        self,
        select_query: sql.Composable,
        params: Sequence[Any],
        batch_size: int,
        *,
        bulk: bool,
    ) -> Iterator[tuple[int, list[int]]]:
        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            _ = cols
            return table.QTable({"pgc": np.asarray(pgcs, dtype=np.int64)}, copy=False)

        for offset, tbl in self._iter_copy_pgc_batches(
            select_query,
            params,
            ("int4",),
            _build,
            batch_size,
            bulk=bulk,
        ):
            yield offset, [int(pgc) for pgc in tbl["pgc"]]

    def iter_corrected_photometry_batches(
        self,
        dt: datetime.datetime,
        batch_size: int,
    ) -> Iterator[tuple[int, table.QTable]]:
        probed_pgcs = self._probe_changed_pgcs(dt, BULK_NEW_RECORDS_PGC_THRESHOLD + 1)
        if not probed_pgcs:
            return iter(())

        phot_units = {
            name: col.unit for name, col in self.get_table_metadata("layer2", "photometry").columns.items() if col.unit
        }
        object_units = {
            name: col.unit for name, col in self.get_table_metadata("layer2", "objects").columns.items() if col.unit
        }
        geometry_units = {
            name: col.unit for name, col in self.get_table_metadata("layer2", "geometry").columns.items() if col.unit
        }
        mag_unit = u.Unit(phot_units["mag"])
        e_mag_unit = u.Unit(phot_units["e_mag"])
        ebv_unit = u.Unit(object_units["ebv"])
        a25_unit = u.Unit(geometry_units["a25"])
        b25_unit = u.Unit(geometry_units["b25"])

        bulk = len(probed_pgcs) > BULK_NEW_RECORDS_PGC_THRESHOLD
        if bulk:
            pgc_filter = sql.SQL("p.pgc IN (SELECT pgc FROM common.pgc_changes WHERE changed_at > %s)")
            params: list[Any] = [dt]
        else:
            pgc_filter = sql.SQL("p.pgc = ANY(%s::int[])")
            params = [probed_pgcs]
        select_query = sql.SQL(
            """
            SELECT p.pgc, p.band, p.mag, p.e_mag, o.ebv, m.t, g.a25, g.b25, b.photsys, b.name
            FROM layer2.photometry AS p
            LEFT JOIN layer2.objects AS o ON o.pgc = p.pgc
            LEFT JOIN layer2.morphology AS m ON m.pgc = p.pgc
            LEFT JOIN layer2.geometry AS g ON g.pgc = p.pgc
            JOIN photometry.calib_bands AS cb ON cb.id = p.band
            JOIN photometry.bands AS b ON b.id = cb.band
            WHERE {}
            ORDER BY p.pgc
            """
        ).format(pgc_filter)

        def _build(pgcs: list[int], cols: Sequence[list[Any]]) -> table.QTable:
            bands, mags, e_mags, ebv, morph_t, a25, b25, photsys, filt = cols
            return table.QTable(
                {
                    "pgc": np.asarray(pgcs, dtype=np.int64),
                    "band": np.asarray(bands, dtype=str),
                    "mag": u.Quantity(np.asarray(mags, dtype=np.float64), mag_unit, copy=False),
                    "e_mag": u.Quantity(np.asarray(e_mags, dtype=np.float64), e_mag_unit, copy=False),
                    "ebv": u.Quantity(_optional_floats(ebv), ebv_unit, copy=False),
                    "t": _optional_floats(morph_t),
                    "a25": u.Quantity(_optional_floats(a25), a25_unit, copy=False),
                    "b25": u.Quantity(_optional_floats(b25), b25_unit, copy=False),
                    "a_ebv": u.Quantity(
                        np.fromiter(
                            (
                                _A_EBV_BY_BAND.get((str(system), str(name)), np.nan)
                                for system, name in zip(photsys, filt, strict=True)
                            ),
                            dtype=np.float64,
                            count=len(photsys),
                        ),
                        u.dimensionless_unscaled,
                        copy=False,
                    ),
                },
                copy=False,
            )

        return self._iter_copy_pgc_batches(
            select_query,
            params,
            ("int4", "text", "float4", "float4", "float4", "float4", "float4", "float4", "text", "text"),
            _build,
            batch_size,
            bulk=bulk,
        )

    def get_error_object_types(self) -> set[str]:
        rows = self._storage.query("SELECT type_name FROM nature.object_type WHERE objclass = 'err'")
        return {str(row["type_name"]) for row in rows}

    def get_modified_object_pgcs(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        rows = self._storage.query(
            """
            SELECT p.pgc
            FROM (
              SELECT DISTINCT c.pgc
              FROM common.pgc_changes AS c
              WHERE c.changed_at > %s AND c.pgc > %s
            ) AS p
            WHERE (
                EXISTS (
                  SELECT 1
                  FROM layer0.records AS o
                  JOIN designation.data AS d ON d.record_id = o.id
                  WHERE o.pgc = p.pgc
                )
                OR EXISTS (
                  SELECT 1
                  FROM layer0.records AS o
                  JOIN nature.data AS n ON n.record_id = o.id
                  WHERE o.pgc = p.pgc
                )
                OR EXISTS (
                  SELECT 1
                  FROM layer0.records AS o
                  JOIN icrs.data AS i ON i.record_id = o.id
                  WHERE o.pgc = p.pgc
                )
              )
            ORDER BY p.pgc
            LIMIT %s
            """,
            params=[dt, offset, limit],
        )
        return table.QTable({"pgc": [int(row["pgc"]) for row in rows]})

    def get_designation_records_for_pgcs(
        self,
        pgcs: list[int],
        priority_masks: Sequence[str],
    ) -> table.QTable:
        if not pgcs:
            return table.QTable({"pgc": [], "design": []})
        priority_case = "\n".join(
            [
                "CASE",
                *[f"  WHEN l1.design ~ '^{mask}$' THEN {i}" for i, mask in enumerate(priority_masks)],
                f"  ELSE {len(priority_masks)}",
                "END",
            ]
        )
        rows = self._storage.query(
            f"""
            WITH ranked AS (
              SELECT
                o.pgc,
                l1.design,
                {priority_case} AS prio
              FROM designation.data AS l1
              JOIN layer0.records AS o ON l1.record_id = o.id
              WHERE o.pgc = ANY(%s)
            ),
            best AS (
              SELECT pgc, MIN(prio) AS prio
              FROM ranked
              GROUP BY pgc
            ),
            filtered AS (
              SELECT r.pgc, r.design
              FROM ranked AS r
              JOIN best AS b ON b.pgc = r.pgc AND b.prio = r.prio
            ),
            counted AS (
              SELECT
                pgc,
                design,
                ROW_NUMBER() OVER (
                  PARTITION BY pgc
                  ORDER BY COUNT(*) DESC, design
                ) AS rn
              FROM filtered
              GROUP BY pgc, design
            )
            SELECT pgc, design
            FROM counted
            WHERE rn = 1
            ORDER BY pgc
            """,
            params=[pgcs],
        )
        return table.QTable(
            {
                "pgc": [int(row["pgc"]) for row in rows],
                "design": [row["design"] for row in rows],
            }
        )

    def get_nature_records_for_pgcs(self, pgcs: list[int]) -> table.QTable:
        if not pgcs:
            return table.QTable({"pgc": [], "type_name": []})
        rows = self._storage.query(
            """
            WITH counted AS (
              SELECT
                o.pgc,
                l1.type_name,
                ROW_NUMBER() OVER (
                  PARTITION BY o.pgc
                  ORDER BY COUNT(*) DESC, l1.type_name
                ) AS rn
              FROM nature.data AS l1
              JOIN layer0.records AS o ON l1.record_id = o.id
              WHERE o.pgc = ANY(%s)
              GROUP BY o.pgc, l1.type_name
            )
            SELECT pgc, type_name
            FROM counted
            WHERE rn = 1
            ORDER BY pgc
            """,
            params=[pgcs],
        )
        return table.QTable(
            {
                "pgc": [int(row["pgc"]) for row in rows],
                "type_name": [row["type_name"] for row in rows],
            }
        )

    def get_layer2_icrs(self, pgcs: list[int]) -> table.QTable:
        empty = table.QTable({"pgc": [], "ra": [], "e_ra": [], "dec": [], "e_dec": []})
        if not pgcs:
            return empty
        rows = self._storage.query(
            """
            SELECT pgc, ra, e_ra, dec, e_dec
            FROM layer2.objects
            WHERE pgc = ANY(%s)
              AND ra IS NOT NULL
              AND dec IS NOT NULL
              AND e_ra IS NOT NULL
              AND e_dec IS NOT NULL
            ORDER BY pgc
            """,
            params=[pgcs],
        )
        if not rows:
            return empty
        objects_info = self.get_table_metadata("layer2", "objects")
        units = {name: col.unit for name, col in objects_info.columns.items() if col.unit}
        return table.QTable(
            {
                "pgc": [int(row["pgc"]) for row in rows],
                "ra": u.Quantity([float(row["ra"]) for row in rows], u.Unit(units["ra"])),
                "e_ra": u.Quantity([float(row["e_ra"]) for row in rows], u.Unit(units["e_ra"])),
                "dec": u.Quantity([float(row["dec"]) for row in rows], u.Unit(units["dec"])),
                "e_dec": u.Quantity([float(row["e_dec"]) for row in rows], u.Unit(units["e_dec"])),
            }
        )

    def get_icrs_records_for_pgcs(self, pgcs: list[int]) -> table.QTable:
        empty = table.QTable({"pgc": [], "ra": [], "e_ra": [], "dec": [], "e_dec": []})
        if not pgcs:
            return empty
        rows = self._storage.query(
            """
            WITH src AS (
              SELECT o.pgc, l1.ra, l1.e_ra, l1.dec, l1.e_dec, t.datatype
              FROM icrs.data AS l1
              JOIN layer0.records AS o ON l1.record_id = o.id
              JOIN layer0.tables AS t ON o.table_id = t.id
              WHERE o.pgc = ANY(%s)
            ),
            filtered AS (
              SELECT s.pgc, s.ra, s.e_ra, s.dec, s.e_dec
              FROM src AS s
              WHERE s.datatype <> 'compilation'
                 OR NOT EXISTS (
                   SELECT 1
                   FROM src AS s2
                   WHERE s2.pgc = s.pgc AND s2.datatype <> 'compilation'
                 )
            )
            SELECT
              pgc,
              SUM(ra / (e_ra * e_ra)) / SUM(1.0 / (e_ra * e_ra)) AS ra,
              1.0 / SQRT(SUM(1.0 / (e_ra * e_ra))) AS e_ra,
              SUM(dec / (e_dec * e_dec)) / SUM(1.0 / (e_dec * e_dec)) AS dec,
              1.0 / SQRT(SUM(1.0 / (e_dec * e_dec))) AS e_dec
            FROM filtered
            GROUP BY pgc
            ORDER BY pgc
            """,
            params=[pgcs],
        )
        if not rows:
            return empty
        icrs_table = layer1.get_catalog_object_type(layer1.Catalog.ICRS).layer1_table()
        icrs_schema, icrs_name = icrs_table.split(".", maxsplit=1)
        icrs_info = self.get_table_metadata(icrs_schema, icrs_name)
        units = {name: col.unit for name, col in icrs_info.columns.items() if col.unit}
        return table.QTable(
            {
                "pgc": [int(row["pgc"]) for row in rows],
                "ra": u.Quantity([float(row["ra"]) for row in rows], u.Unit(units["ra"])),
                "e_ra": u.Quantity([float(row["e_ra"]) for row in rows], u.Unit(units["e_ra"])),
                "dec": u.Quantity([float(row["dec"]) for row in rows], u.Unit(units["dec"])),
                "e_dec": u.Quantity([float(row["e_dec"]) for row in rows], u.Unit(units["e_dec"])),
            }
        )

    def get_new_designation_records(self, dt: datetime.datetime, limit: int, offset: int) -> table.QTable:
        rows = self._query_new_pgc_records("designation.data", "l1.design", dt, limit, offset)
        return table.QTable(
            {
                "pgc": [int(r["pgc"]) for r in rows],
                "design": [r["design"] for r in rows],
            }
        )

    def get_table_metadata(self, schema: str, table: str) -> postgres.TableInfo:
        return postgres.get_table_metadata(self._storage, schema, table)

    def get_table_record_count(self, table_name: str) -> int:
        layer0.require_table_id(self._storage, table_name)
        row = self._get_table_progress_funnel([table_name]).get(table_name)
        if row is None:
            return 0
        return int(row["total_records"])

    def get_rawdata_page_stats(self, table_name: str) -> tuple[int, float]:
        row = self._storage.query_one(
            """
            WITH rel AS (
                SELECT format('%%I.%%I', %s::text, %s::text)::regclass AS oid
            )
            SELECT
                pg_relation_size(rel.oid) / current_setting('block_size')::int AS pages,
                c.reltuples AS reltuples,
                c.relpages AS relpages
            FROM rel JOIN pg_class c ON c.oid = rel.oid
            """,
            params=[layer0.RAWDATA_SCHEMA, table_name],
        )
        pages = int(row["pages"])
        if pages == 0:
            return 0, 1.0
        if row["reltuples"] > 0 and row["relpages"] > 0:
            return pages, float(row["reltuples"]) / int(row["relpages"])
        count = self._storage.query_one(
            sql.SQL("SELECT count(*) AS n FROM {}.{}").format(
                sql.Identifier(layer0.RAWDATA_SCHEMA), sql.Identifier(table_name)
            )
        )
        return pages, max(1.0, int(count["n"]) / pages)

    def count_rawdata(self, table_name: str, row_filter: sql.Composable | None = None) -> int:
        table = sql.SQL("{}.{}").format(sql.Identifier(layer0.RAWDATA_SCHEMA), sql.Identifier(table_name))
        if row_filter is None:
            query = sql.SQL("SELECT COUNT(*) AS n FROM {}").format(table)
        else:
            query = sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE {}").format(table, row_filter)
        return int(self._storage.query(query, read_only=True)[0]["n"])

    def fetch_rawdata_keyset(
        self,
        table_name: str,
        columns: Sequence[str],
        after_id: str,
        limit: int,
        row_filter: sql.Composable,
    ) -> list[dict[str, Any]]:
        id_col = sql.Identifier(layer0.INTERNAL_ID_COLUMN_NAME)
        query = sql.SQL("SELECT {} FROM {}.{} WHERE {} > %s AND {} ORDER BY {} ASC LIMIT %s").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in [layer0.INTERNAL_ID_COLUMN_NAME, *columns]),
            sql.Identifier(layer0.RAWDATA_SCHEMA),
            sql.Identifier(table_name),
            id_col,
            row_filter,
            id_col,
        )
        return list(self._storage.query(query, params=[after_id, limit], read_only=True))

    def fetch_rawdata_pages(
        self,
        table_name: str,
        columns: Sequence[str],
        start_page: int,
        end_page: int,
    ) -> list[dict[str, Any]]:
        query = sql.SQL("SELECT {} FROM {}.{} WHERE ctid >= %s::tid AND ctid < %s::tid").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in [layer0.INTERNAL_ID_COLUMN_NAME, *columns]),
            sql.Identifier(layer0.RAWDATA_SCHEMA),
            sql.Identifier(table_name),
        )
        return list(self._storage.query(query, params=[f"({start_page},0)", f"({end_page},0)"]))

    def save_structured_data(
        self,
        catalog: layer1.Catalog,
        columns: Sequence[str],
        ids: Sequence[str],
        data: list[list[Any]],
        *,
        skip_foreign_keys: bool = False,
    ) -> None:
        object_cls = layer1.get_catalog_object_type(catalog)
        try:
            with self.with_tx():
                # Large uploads skip per-row FK triggers; IDs already come from layer0/rawdata.
                # Small uploads keep FK checks out of caution.
                if skip_foreign_keys:
                    self._storage.exec("SET LOCAL session_replication_role = replica")
                layer1.save_structured_data(
                    self._storage,
                    object_cls.layer1_table(),
                    columns,
                    ids,
                    data,
                    object_cls.layer1_primary_keys(),
                    track_changes=False,
                )
        except psycopg.errors.ForeignKeyViolation as e:
            raise RuntimeError(layer1.format_foreign_key_violation(e)) from e

    def analyze(self, table_name: str) -> None:
        schema, name = table_name.split(".", maxsplit=1)
        self._storage.exec(sql.SQL("ANALYZE {}").format(sql.Identifier(schema, name)))

    def vacuum_analyze(self, table_name: str) -> None:
        schema, name = table_name.split(".", maxsplit=1)
        self._storage.exec(sql.SQL("VACUUM (ANALYZE) {}").format(sql.Identifier(schema, name)))

    def touch_table(self, table_name: str) -> None:
        with self.with_tx():
            table_id = layer0.require_table_id(self._storage, table_name)
            layer0.touch_tables(self._storage, [table_id])
            layer0.touch_table_pgcs(self._storage, table_id)

    def _probe_changed_pgcs(self, dt: datetime.datetime, limit: int) -> list[int]:
        rows_result = self._storage.query(
            """
            SELECT DISTINCT pgc
            FROM common.pgc_changes
            WHERE changed_at > %s
            ORDER BY pgc ASC
            LIMIT %s
            """,
            params=[dt, limit],
        )
        return [int(row["pgc"]) for row in rows_result]

    def _iter_new_pgc_batches(
        self,
        layer1_table: str,
        select_columns: LiteralString,
        copy_types: Sequence[str],
        build_table: Callable[[list[int], Sequence[list[Any]]], table.QTable],
        dt: datetime.datetime,
        batch_size: int,
        *,
        extra_joins: LiteralString = "",
    ) -> Iterator[tuple[int, table.QTable]]:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        probed_pgcs = self._probe_changed_pgcs(dt, BULK_NEW_RECORDS_PGC_THRESHOLD + 1)
        if not probed_pgcs:
            return iter(())

        l1_schema, l1_name = layer1_table.split(".", maxsplit=1)
        l1_ident = sql.Identifier(l1_schema, l1_name)
        bulk = len(probed_pgcs) > BULK_NEW_RECORDS_PGC_THRESHOLD
        if bulk:
            select_query = sql.SQL(
                """
                SELECT o.pgc, {}
                FROM {} AS l1
                JOIN layer0.records AS o ON l1.record_id = o.id
                {}
                WHERE o.pgc IN (
                    SELECT pgc
                    FROM common.pgc_changes
                    WHERE changed_at > %s
                )
                ORDER BY o.pgc ASC
                """
            ).format(sql.SQL(select_columns), l1_ident, sql.SQL(extra_joins))
            params: list[Any] = [dt]
        else:
            select_query = sql.SQL(
                """
                SELECT o.pgc, {}
                FROM layer0.records AS o
                JOIN {} AS l1 ON l1.record_id = o.id
                {}
                WHERE o.pgc = ANY(%s::int[])
                ORDER BY o.pgc ASC
                """
            ).format(sql.SQL(select_columns), l1_ident, sql.SQL(extra_joins))
            params = [probed_pgcs]

        return self._iter_copy_pgc_batches(
            select_query,
            params,
            copy_types,
            build_table,
            batch_size,
            bulk=bulk,
        )

    def _iter_copy_pgc_batches(
        self,
        select_query: sql.Composable,
        params: Sequence[Any],
        copy_types: Sequence[str],
        build_table: Callable[[list[int], Sequence[list[Any]]], table.QTable],
        batch_size: int,
        *,
        bulk: bool,
    ) -> Iterator[tuple[int, table.QTable]]:
        # COPY TO STDOUT preserves parallel query execution (unlike server-side cursors)
        # and streams on a dedicated read-only connection so save() can commit batches separately.
        copy_query = sql.SQL("COPY ({}) TO STDOUT (FORMAT BINARY)").format(select_query)
        ncols = len(copy_types) - 1
        with self._storage.get_pool().connection() as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                if bulk:
                    # Index lookups by record_id are random disk reads across layer1 heaps;
                    # 128 MB across 3 workers keeps Parallel Hash within the 2 GB /dev/shm limit.
                    conn.execute("SET LOCAL enable_nestloop = off")
                    conn.execute(sql.SQL("SET LOCAL work_mem = {}").format(sql.Literal(_BULK_WORK_MEM)))
                    conn.execute(
                        sql.SQL("SET LOCAL max_parallel_workers_per_gather = {}").format(
                            sql.Literal(_BULK_PARALLEL_WORKERS)
                        )
                    )
                    conn.execute("SET LOCAL jit = off")
                with conn.cursor() as cur:
                    with cur.copy(copy_query, params) as copy:
                        copy.set_types(copy_types)
                        pgcs: list[int] = []
                        cols: list[list[Any]] = [[] for _ in range(ncols)]
                        distinct_pgcs = 0
                        prev_pgc: int | None = None
                        offset = 0
                        for row in copy.rows():
                            pgc = int(row[0])
                            if pgc != prev_pgc:
                                if distinct_pgcs >= batch_size and prev_pgc is not None:
                                    yield offset, build_table(pgcs, cols)
                                    offset = prev_pgc
                                    pgcs = []
                                    cols = [[] for _ in range(ncols)]
                                    distinct_pgcs = 0
                                prev_pgc = pgc
                                distinct_pgcs += 1
                            pgcs.append(pgc)
                            for idx in range(ncols):
                                cols[idx].append(row[idx + 1])
                        if pgcs:
                            yield offset, build_table(pgcs, cols)

    def _query_new_pgc_records(
        self,
        layer1_table: str,
        select_columns: str,
        dt: datetime.datetime,
        limit: int,
        offset: int,
        extra_joins: str = "",
    ) -> list[dict[str, Any]]:
        query = f"""SELECT o.pgc, {select_columns}
        FROM {layer1_table} AS l1
        JOIN layer0.records AS o ON l1.record_id = o.id
        {extra_joins}
        WHERE o.pgc IN (
            SELECT c.pgc
            FROM (
                SELECT DISTINCT pgc
                FROM common.pgc_changes
                WHERE changed_at > %s AND pgc > %s
            ) AS c
            WHERE EXISTS (
                SELECT 1
                FROM layer0.records AS o2
                JOIN {layer1_table} AS l2 ON l2.record_id = o2.id
                WHERE o2.pgc = c.pgc
            )
            ORDER BY c.pgc
            LIMIT %s
        )
        ORDER BY o.pgc ASC"""
        return self._storage.query(query, params=[dt, offset, limit])

    def list_tables_needing_statistics_refresh(self) -> list[tuple[str, datetime.datetime]]:
        rows = self._storage.query(
            """
            SELECT table_name, modification_dt
            FROM layer0.tables
            WHERE statistics_refresh_dt IS NULL OR modification_dt > statistics_refresh_dt
            ORDER BY table_name
            """
        )
        return [(row["table_name"], row["modification_dt"]) for row in rows]

    def save_table_statistics(
        self,
        table_name: str,
        progress: table_statistics.TableProgress,
        observed_modification_dt: datetime.datetime,
    ) -> None:
        self._storage.exec(
            """
            UPDATE layer0.tables
            SET statistics = %s::jsonb, statistics_refresh_dt = %s
            WHERE table_name = %s
            """,
            params=[_statistics_to_json(progress), observed_modification_dt, table_name],
        )

    def get_column_progress(self, table_name: str) -> dict[str, table_statistics.ColumnProgress]:
        meta = self.get_table_metadata(layer0.RAWDATA_SCHEMA, table_name)
        columns = [
            (name, info.data_type) for name, info in meta.columns.items() if name != layer0.INTERNAL_ID_COLUMN_NAME
        ]
        if not columns:
            return {}

        select_parts: list[sql.Composable] = []
        for index, (name, data_type) in enumerate(columns):
            select_parts.append(
                sql.SQL("COUNT({}) AS {}").format(sql.Identifier(name), sql.Identifier(f"__nn_{index}"))
            )
            if _supports_min_max(data_type):
                select_parts.extend(_min_max_select_parts(name, data_type, index))

        query = sql.SQL("SELECT {} FROM {}.{}").format(
            sql.SQL(", ").join(select_parts),
            sql.Identifier(layer0.RAWDATA_SCHEMA),
            sql.Identifier(table_name),
        )
        row = self._storage.query_one(query)

        result: dict[str, table_statistics.ColumnProgress] = {}
        for index, (name, data_type) in enumerate(columns):
            min_value: table_statistics.StatValue | None = None
            max_value: table_statistics.StatValue | None = None
            if _supports_min_max(data_type):
                min_value = _stat_value(row[f"__min_{index}"])
                max_value = _stat_value(row[f"__max_{index}"])
            result[name] = table_statistics.ColumnProgress(
                non_null_count=int(row[f"__nn_{index}"]),
                min=min_value,
                max=max_value,
            )
        return result

    def get_table_progress(
        self,
        table_names: list[str] | None = None,
    ) -> dict[str, table_statistics.TableProgress]:
        catalogs = list(layer1.Catalog)
        catalog_names = [catalog.value for catalog in catalogs]

        errgr = concurrency.ErrorGroup()
        funnel_task = errgr.run(self._get_table_progress_funnel, table_names)
        catalog_tasks = {catalog: errgr.run(self._get_catalog_progress, catalog, table_names) for catalog in catalogs}
        errgr.wait()

        funnel = funnel_task.result()
        empty_catalogs = {name: table_statistics.CatalogProgress(structured=0) for name in catalog_names}

        result: dict[str, table_statistics.TableProgress] = {
            table_name: table_statistics.TableProgress(
                total_records=int(row["total_records"]),
                unprocessed=int(row["unprocessed"]),
                pending_triage=int(row["pending_triage"]),
                resolved_unsubmitted=int(row["resolved_unsubmitted"]),
                submitted=int(row["submitted"]),
                catalogs=dict(empty_catalogs),
            )
            for table_name, row in funnel.items()
        }

        for catalog in catalogs:
            catalog_rows = catalog_tasks[catalog].result()
            alias = catalog.value
            for table_name, catalog_progress in catalog_rows.items():
                if table_name not in result:
                    result[table_name] = table_statistics.TableProgress(
                        total_records=0,
                        unprocessed=0,
                        pending_triage=0,
                        resolved_unsubmitted=0,
                        submitted=0,
                        catalogs=dict(empty_catalogs),
                    )
                result[table_name].catalogs[alias] = catalog_progress

        return result

    def _get_table_progress_funnel(self, table_names: list[str] | None) -> dict[str, dict[str, Any]]:
        where_clause, params = _progress_table_filter(table_names)
        rows = self._storage.query(
            f"""
            SELECT t.table_name,
                   COUNT(*) AS total_records,
                   COUNT(*) FILTER (WHERE c.record_id IS NULL) AS unprocessed,
                   COUNT(*) FILTER (
                       WHERE c.record_id IS NOT NULL AND c.triage_status = 'pending'
                   ) AS pending_triage,
                   COUNT(*) FILTER (
                       WHERE c.triage_status = 'resolved' AND r.pgc IS NULL
                   ) AS resolved_unsubmitted,
                   COUNT(*) FILTER (WHERE r.pgc IS NOT NULL) AS submitted
            FROM layer0.records AS r
            JOIN layer0.tables AS t ON r.table_id = t.id
            LEFT JOIN layer0.crossmatch AS c ON c.record_id = r.id
            {where_clause}
            GROUP BY t.table_name, t.id
            ORDER BY t.table_name
            """,
            params=params,
        )
        return {row["table_name"]: row for row in rows}

    def _get_catalog_progress(
        self,
        catalog: layer1.Catalog,
        table_names: list[str] | None,
    ) -> dict[str, table_statistics.CatalogProgress]:
        object_cls = layer1.get_catalog_object_type(catalog)
        layer1_table = object_cls.layer1_table()
        where_clause, params = _progress_table_filter(table_names)
        rows = self._storage.query(
            f"""
            SELECT t.table_name, COUNT(*) AS structured
            FROM (
                SELECT DISTINCT record_id
                FROM {layer1_table}
            ) AS d
            JOIN layer0.records AS r ON r.id = d.record_id
            JOIN layer0.tables AS t ON r.table_id = t.id
            {where_clause}
            GROUP BY t.table_name, t.id
            """,
            params=params,
        )
        return {row["table_name"]: table_statistics.CatalogProgress(structured=int(row["structured"])) for row in rows}

    def crossmatch_table(
        self,
        table_name: str,
        row_filter: sql.Composable | None = None,
    ) -> tuple[int, int]:
        table_id = layer0.require_table_id(self._storage, table_name)
        if row_filter is None:
            row = self._storage.query_one(
                "SELECT COUNT(*) AS cnt FROM layer0.records WHERE table_id = %s AND pgc IS NULL",
                params=[table_id],
            )
            return table_id, int(row["cnt"])
        unsubmitted = sql.SQL("({}) AND rec.pgc IS NULL").format(row_filter)
        row = self._storage.query_one(
            crossmatch_query.filtered_record_count(table_name, unsubmitted), params=[table_id]
        )
        return table_id, int(row["cnt"])

    @contextlib.contextmanager
    def crossmatch_source(
        self,
        table_id: int,
        table_name: str,
        row_filter: sql.Composable | None,
        pgc_column: str | None,
        radius_deg: float,
        record_count: int,
        *,
        include_redshift: bool,
        include_nature: bool,
    ) -> Generator[CrossmatchSource]:
        bulk = record_count > crossmatch_query.BULK_THRESHOLD
        query = crossmatch_query.crossmatch_input(
            crossmatch_query.table_records(table_name, row_filter, pgc_column),
            include_redshift=include_redshift,
            include_nature=include_nature,
            bulk=bulk,
        )
        with self._crossmatch_cursor("crossmatch_input", query, table_id, radius_deg, bulk=bulk) as source:
            yield source

    @contextlib.contextmanager
    def select_crossmatch_source(
        self,
        table_id: int,
        table_name: str,
        row_filter: sql.Composable | None,
        pgc_column: str | None,
        radius_deg: float,
        record_count: int,
        *,
        use_coordinates: bool,
        use_names: bool,
    ) -> Generator[CrossmatchSource]:
        bulk = record_count > crossmatch_query.BULK_THRESHOLD
        query = crossmatch_query.select_crossmatch_input(
            crossmatch_query.table_records(table_name, row_filter, pgc_column),
            use_coordinates=use_coordinates,
            use_names=use_names,
            bulk=bulk,
        )
        with self._crossmatch_cursor("select_crossmatch_input", query, table_id, radius_deg, bulk=bulk) as source:
            yield source

    @contextlib.contextmanager
    def _crossmatch_cursor(
        self,
        name: str,
        query: sql.Composable,
        table_id: int,
        radius_deg: float,
        *,
        bulk: bool,
    ) -> Generator[CrossmatchSource]:
        with self._storage.get_pool().connection() as conn:
            # Index lookups by record_id are random disk reads; hash joins over sequential scans are far cheaper
            # for whole tables. WITH HOLD materializes the result at commit so no snapshot is held while batching.
            with conn.transaction():
                if bulk:
                    conn.execute("SET LOCAL enable_nestloop = off")
                conn.execute("SET LOCAL cursor_tuple_fraction = 1")
                conn.execute("SET LOCAL jit = off")
                # RA above 180 deg is valid but makes PostGIS emit a NOTICE per row when casting to geography.
                conn.execute("SET LOCAL client_min_messages = warning")
                cursor = conn.cursor(name, withhold=True)
                cursor.execute(query, {"table_id": table_id, "radius": radius_deg})
            try:
                yield CrossmatchSource(cursor)
            finally:
                cursor.close()

    def layer2_pgcs(self, pgcs: list[int]) -> set[int]:
        return crossmatch_data.layer2_pgcs(self._storage, pgcs)

    @contextlib.contextmanager
    def submit_crossmatch_plan(self, selection: crossmatch_submit.SubmitSelection) -> Generator[tuple[int, int]]:
        # The plan is a session temp table, so every batch must run on the same connection.
        with self._storage.get_pool().connection() as conn:
            self._storage.set_thread_conn(conn)
            try:
                conn.execute("SET jit = off")
                with conn.transaction():
                    table_id = layer0.require_table_id(self._storage, selection.table_name)
                    # Index lookups by record_id are random disk reads; hash joins over sequential scans are far
                    # cheaper for whole tables.
                    conn.execute("SET LOCAL enable_nestloop = off")
                    total = crossmatch_submit.create_submit_plan(self._storage, table_id, selection)
                yield table_id, total
            finally:
                try:
                    crossmatch_submit.drop_submit_plan(self._storage)
                    conn.execute("RESET jit")
                finally:
                    self._storage.set_thread_conn(None)

    def submit_crossmatch_batch(self, table_id: int, start: int, stop: int) -> tuple[int, int]:
        with self._storage.get_connection().transaction():
            return crossmatch_submit.submit_plan_batch(self._storage, table_id, start, stop)

    def submit_crossmatch_v2_table(self, selection: crossmatch_submit_v2.SubmitV2Selection) -> tuple[int, int]:
        table_id = layer0.require_table_id(self._storage, selection.table_name)
        total = crossmatch_submit_v2.count_eligible_record_ids(self._storage, table_id, selection)
        return table_id, total

    @contextlib.contextmanager
    def submit_crossmatch_v2_source(
        self,
        table_id: int,
        selection: crossmatch_submit_v2.SubmitV2Selection,
        record_count: int,
    ) -> Generator[crossmatch_submit_v2.SubmitV2Source]:
        bulk = record_count > crossmatch_query.BULK_THRESHOLD
        with crossmatch_submit_v2.stream_table_pairs(self._storage, table_id, selection, bulk=bulk) as source:
            yield source

    def write_submit_crossmatch_v2_batch(
        self,
        table_id: int,
        new_ids: Sequence[str],
        existing_pairs: Sequence[tuple[str, int]],
    ) -> tuple[int, int]:
        if not new_ids and not existing_pairs:
            return 0, 0
        with self.with_tx():
            new_count, existing_count = crossmatch_submit_v2.write_submitted_batch(
                self._storage, new_ids, existing_pairs
            )
            if new_count + existing_count > 0:
                layer0.touch_tables(self._storage, [table_id])
            return new_count, existing_count

    @contextlib.contextmanager
    def submit_crossmatch_manual_plan(
        self, selection: crossmatch_submit_manual.SubmitManualSelection
    ) -> Generator[tuple[int, int]]:
        with self._storage.get_pool().connection() as conn:
            self._storage.set_thread_conn(conn)
            try:
                conn.execute("SET jit = off")
                with conn.transaction():
                    table_id = layer0.require_table_id(self._storage, selection.table_name)
                    conn.execute("SET LOCAL enable_nestloop = off")
                    total = crossmatch_submit_manual.create_submit_plan(self._storage, table_id, selection)
                yield table_id, total
            finally:
                try:
                    crossmatch_submit_manual.drop_submit_plan(self._storage)
                    conn.execute("RESET jit")
                finally:
                    self._storage.set_thread_conn(None)

    def submit_crossmatch_manual_batch(self, table_id: int, start: int, stop: int) -> tuple[int, int]:
        with self._storage.get_connection().transaction():
            return crossmatch_submit_manual.submit_plan_batch(self._storage, table_id, start, stop)

    def preview_submit_crossmatch(
        self, selection: crossmatch_submit.SubmitSelection, sample_size: int
    ) -> list[dict[str, Any]]:
        table_id = layer0.require_table_id(self._storage, selection.table_name)
        rows = self._storage.query(crossmatch_submit.sample_query(selection), params=[table_id, sample_size])
        return crossmatch_submit.preview_rows(list(rows))

    def estimate_submit_eligible_percent(self, selection: crossmatch_submit.SubmitSelection) -> float:
        table_id = layer0.require_table_id(self._storage, selection.table_name)
        query = crossmatch_submit.estimate_eligible_rate_query(selection)
        percent = _TABLESAMPLE_RATE_START_PERCENT
        while True:
            row = self._storage.query(query, params=[percent, table_id], read_only=True)[0]
            scanned = int(row["scanned"])
            passing = int(row["passing"])
            if scanned >= _TABLESAMPLE_MIN_SCANNED or percent >= 100.0:
                if scanned == 0:
                    return 0.0
                return round(100.0 * passing / scanned, 1)
            percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

    def preview_submit_crossmatch_v2(
        self, selection: crossmatch_submit_v2.SubmitV2Selection, sample_size: int
    ) -> tuple[list[crossmatch_submit_v2.SubmitV2Decision], float, int]:
        table_id = layer0.require_table_id(self._storage, selection.table_name)
        return crossmatch_submit_v2.preview_decisions(self._storage, table_id, selection, sample_size)

    def preview_submit_crossmatch_v2_rows(
        self, decisions: list[crossmatch_submit_v2.SubmitV2Decision]
    ) -> list[dict[str, Any]]:
        return crossmatch_submit_v2.preview_rows(self._storage, decisions)

    def preview_submit_crossmatch_manual(
        self, selection: crossmatch_submit_manual.SubmitManualSelection, sample_size: int
    ) -> tuple[list[crossmatch_submit_manual.SubmitManualDecision], int]:
        table_id = layer0.require_table_id(self._storage, selection.table_name)
        return crossmatch_submit_manual.preview_decisions(self._storage, table_id, selection, sample_size)

    def preview_submit_crossmatch_manual_rows(
        self, decisions: list[crossmatch_submit_manual.SubmitManualDecision]
    ) -> list[dict[str, Any]]:
        return crossmatch_submit_manual.preview_rows(self._storage, decisions)

    def sample_crossmatch_records(
        self,
        table_name: str,
        limit: int,
        row_filter: sql.Composable | None = None,
    ) -> tuple[list[str], int, int]:
        table_id = layer0.require_table_id(self._storage, table_name)
        counts = self._storage.query_one(
            """
            SELECT COUNT(*)::int AS total,
                   COUNT(*) FILTER (WHERE pgc IS NULL)::int AS eligible
            FROM layer0.records
            WHERE table_id = %s
            """,
            params=[table_id],
        )
        total, eligible = int(counts["total"]), int(counts["eligible"])
        if total == 0 or eligible == 0:
            return [], 0, total

        if row_filter is None:
            if eligible < _TABLESAMPLE_MIN_ROWS_PER_LIMIT * limit:
                rows = self._storage.query(
                    "SELECT id FROM layer0.records WHERE table_id = %s AND pgc IS NULL ORDER BY random() LIMIT %s",
                    params=[table_id, limit],
                    read_only=True,
                )
                return [str(row["id"]) for row in rows], eligible, total

            percent = min(100.0, 100.0 * _TABLESAMPLE_OVERSAMPLING * limit / eligible)
            query = """
                SELECT id FROM layer0.records TABLESAMPLE SYSTEM (%s)
                WHERE table_id = %s AND pgc IS NULL
                ORDER BY random()
                LIMIT %s
            """
            while True:
                rows = self._storage.query(query, params=[percent, table_id, limit], read_only=True)
                if len(rows) >= limit or percent >= 100.0:
                    return [str(row["id"]) for row in rows], eligible, total
                percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

        unsubmitted = sql.SQL("({}) AND rec.pgc IS NULL").format(row_filter)
        if total < _TABLESAMPLE_MIN_ROWS_PER_LIMIT * limit:
            eligible = int(
                self._storage.query_one(filtered_record_count(table_name, unsubmitted), params=[table_id])["cnt"]
            )
            if eligible == 0:
                return [], 0, total
            rows = self._storage.query(
                filtered_record_sample(table_name, unsubmitted),
                params=[table_id, limit],
                read_only=True,
            )
            return [str(row["id"]) for row in rows], eligible, total

        percent = min(100.0, 100.0 * _TABLESAMPLE_OVERSAMPLING * limit / total)
        query = filtered_tablesample(table_name, row_filter)
        while True:
            row = self._storage.query(query, params=[percent, limit], read_only=True)[0]
            scanned, passing = int(row["scanned"]), int(row["passing"])
            if passing >= limit or percent >= 100.0:
                eligible = passing if percent >= 100.0 else round(total * passing / max(scanned, 1))
                return [str(record_id) for record_id in row["ids"]], eligible, total
            percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

    def fetch_crossmatch_inputs(
        self,
        table_name: str,
        record_ids: list[str],
        pgc_column: str | None,
        radius_deg: float,
        *,
        include_redshift: bool,
        include_nature: bool,
    ) -> list[dict[str, Any]]:
        if not record_ids:
            return []
        bulk = len(record_ids) > crossmatch_query.BULK_THRESHOLD
        query = crossmatch_query.crossmatch_input(
            crossmatch_query.id_records(table_name, pgc_column),
            include_redshift=include_redshift,
            include_nature=include_nature,
            bulk=bulk,
        )
        return self._fetch_crossmatch_input_rows(query, record_ids, radius_deg, bulk=bulk)

    def fetch_select_crossmatch_inputs(
        self,
        table_name: str,
        record_ids: list[str],
        pgc_column: str | None,
        radius_deg: float,
        *,
        use_coordinates: bool,
        use_names: bool,
    ) -> list[dict[str, Any]]:
        if not record_ids:
            return []
        bulk = len(record_ids) > crossmatch_query.BULK_THRESHOLD
        query = crossmatch_query.select_crossmatch_input(
            crossmatch_query.id_records(table_name, pgc_column),
            use_coordinates=use_coordinates,
            use_names=use_names,
            bulk=bulk,
        )
        return self._fetch_crossmatch_input_rows(query, record_ids, radius_deg, bulk=bulk)

    def _fetch_crossmatch_input_rows(
        self, query: sql.Composable, record_ids: list[str], radius_deg: float, *, bulk: bool
    ) -> list[dict[str, Any]]:
        if bulk or len(record_ids) < _CROSSMATCH_INPUT_MIN_CHUNK * 2:
            return self._fetch_preview_crossmatch_inputs(query, record_ids, radius_deg, bulk=bulk)

        chunks = [record_ids[i::_CROSSMATCH_INPUT_STREAMS] for i in range(_CROSSMATCH_INPUT_STREAMS)]
        with futures.ThreadPoolExecutor(max_workers=_CROSSMATCH_INPUT_STREAMS) as executor:
            pending = [
                executor.submit(
                    contextvars.copy_context().run,
                    self._fetch_preview_crossmatch_inputs,
                    query,
                    chunk,
                    radius_deg,
                    bulk=False,
                )
                for chunk in chunks
            ]
            return [row for future in pending for row in future.result()]

    def _fetch_preview_crossmatch_inputs(
        self, query: sql.Composable, record_ids: list[str], radius_deg: float, *, bulk: bool
    ) -> list[dict[str, Any]]:
        with self.with_tx():
            self._storage.exec("SET TRANSACTION READ ONLY")
            if bulk:
                self._storage.exec("SET LOCAL enable_nestloop = off")
            self._storage.exec("SET LOCAL jit = off")
            self._storage.exec("SET LOCAL client_min_messages = warning")
            with self._storage.get_connection().cursor() as cursor:
                cursor.execute(query, {"ids": record_ids, "radius": radius_deg})
                return cursor.fetchall()

    def count_rawdata_eligible(self, table_name: str, row_filter: sql.Composable | None = None) -> tuple[int, int]:
        table = sql.SQL("{}.{}").format(sql.Identifier(layer0.RAWDATA_SCHEMA), sql.Identifier(table_name))
        if row_filter is None:
            query = sql.SQL("SELECT COUNT(*) AS total, COUNT(*) AS eligible FROM {}").format(table)
        else:
            query = sql.SQL("SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE {}) AS eligible FROM {}").format(
                row_filter, table
            )
        row = self._storage.query(query, read_only=True)[0]
        return int(row["eligible"]), int(row["total"])

    def sample_rawdata(
        self,
        table_name: str,
        columns: Sequence[str],
        limit: int,
        row_filter: sql.Composable | None = None,
    ) -> list[dict[str, Any]]:
        fields = sql.SQL(", ").join(sql.Identifier(c) for c in [layer0.INTERNAL_ID_COLUMN_NAME, *columns])
        table_ident = sql.Identifier(layer0.RAWDATA_SCHEMA)
        name_ident = sql.Identifier(table_name)
        where = sql.SQL("") if row_filter is None else sql.SQL(" WHERE {}").format(row_filter)

        estimate = self._storage.query_one(
            """
            SELECT reltuples FROM pg_class
            WHERE oid = to_regclass(format('%%I.%%I', %s::text, %s::text))
            """,
            params=[layer0.RAWDATA_SCHEMA, table_name],
        )
        reltuples = float(estimate["reltuples"])
        if reltuples < _TABLESAMPLE_MIN_ROWS_PER_LIMIT * limit:
            query = sql.SQL("SELECT {} FROM {}.{}{} ORDER BY random() LIMIT %s").format(
                fields, table_ident, name_ident, where
            )
            return list(self._storage.query(query, params=[limit], read_only=True))

        percent = min(100.0, 100.0 * _TABLESAMPLE_OVERSAMPLING * limit / reltuples)
        query = sql.SQL("SELECT {} FROM {}.{} TABLESAMPLE SYSTEM (%s){} ORDER BY random() LIMIT %s").format(
            fields, table_ident, name_ident, where
        )
        while True:
            result = list(self._storage.query(query, params=[percent, limit], read_only=True))
            if len(result) >= limit or percent >= 100.0:
                return result
            percent = min(100.0, percent * _TABLESAMPLE_RETRY_FACTOR)

    def probe_structured_insert(
        self,
        table: str,
        columns: Sequence[str],
        ids: Sequence[str],
        data: list[list[Any]],
        conflict_keys: Sequence[str] | None = None,
    ) -> None:
        class _Rollback(Exception):
            pass

        try:
            with self.with_tx():
                layer1.save_structured_data(
                    self._storage,
                    table,
                    list(columns),
                    list(ids),
                    data,
                    list(conflict_keys) if conflict_keys is not None else None,
                    track_changes=False,
                )
                raise _Rollback()
        except _Rollback:
            return

    def set_crossmatch_results(
        self,
        table_id: int,
        rows: Sequence[tuple[str, enums.RecordTriageStatus, Sequence[int | tuple[int, ParameterMatches]]]],
    ) -> None:
        if not rows:
            return
        with self.with_tx():
            crossmatch_data.write_crossmatch_rows(self._storage, rows)
            layer0.touch_tables(self._storage, [table_id])

    def set_crossmatch_candidates(self, table_id: int, rows: Sequence[tuple[str, Sequence[int]]]) -> None:
        if not rows:
            return
        with self.with_tx():
            crossmatch_selection.write_candidate_rows(self._storage, rows)
            layer0.touch_tables(self._storage, [table_id])


def _statistics_to_json(progress: table_statistics.TableProgress) -> str:
    payload = {
        "total_records": progress.total_records,
        "unprocessed": progress.unprocessed,
        "pending_triage": progress.pending_triage,
        "resolved_unsubmitted": progress.resolved_unsubmitted,
        "submitted": progress.submitted,
        "catalogs": {name: {"structured": catalog.structured} for name, catalog in progress.catalogs.items()},
        "columns": {
            name: {
                "non_null_count": column.non_null_count,
                "min": column.min,
                "max": column.max,
            }
            for name, column in progress.columns.items()
        },
    }
    return json.dumps(payload)


def _supports_min_max(data_type: str) -> bool:
    return mapping.type_map.get(data_type, data_type) in _MIN_MAX_TYPES


def _min_max_select_parts(name: str, data_type: str, index: int) -> list[sql.Composable]:
    column = sql.Identifier(name)
    min_alias = sql.Identifier(f"__min_{index}")
    max_alias = sql.Identifier(f"__max_{index}")
    # PostgreSQL has no MIN/MAX for boolean; cast through integer instead.
    if mapping.type_map.get(data_type, data_type) == mapping.TYPE_BOOLEAN:
        return [
            sql.SQL("MIN({}::integer)::boolean AS {}").format(column, min_alias),
            sql.SQL("MAX({}::integer)::boolean AS {}").format(column, max_alias),
        ]
    return [
        sql.SQL("MIN({}) AS {}").format(column, min_alias),
        sql.SQL("MAX({}) AS {}").format(column, max_alias),
    ]


def _stat_value(value: Any) -> table_statistics.StatValue | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if hasattr(value, "item"):
        return _stat_value(value.item())
    return str(value)


def _progress_table_filter(table_names: list[str] | None) -> tuple[str, list[Any]]:
    if table_names is None:
        return "", []
    return "WHERE t.table_name = ANY(%s)", [table_names]


def _column_as_list(col: Any) -> list[Any]:
    if getattr(col, "unit", None) is not None:
        return col.value.tolist()
    return [v.item() if hasattr(v, "item") else v for v in col]
