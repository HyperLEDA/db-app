import abc
import datetime
from collections.abc import Generator
from contextlib import contextmanager

import numpy as np
import structlog
from astropy import table
from opentelemetry import trace

from app.catalogs import layer2
from app.lib.storage import enums, postgres
from app.specs import fieldapi as fieldapi_client
from app.tasks import interface, repository

WATERMARK_SAFETY_MARGIN = datetime.timedelta(minutes=5)

_tracer = trace.get_tracer("tasks.layer2")


@contextmanager
def trace_batch(task_name: str, *, offset: int, input_size: int) -> Generator[trace.Span]:
    with _tracer.start_as_current_span(f"{task_name}.batch") as span:
        span.set_attribute("task.name", task_name)
        span.set_attribute("batch.offset", int(offset))
        span.set_attribute("batch.input_size", int(input_size))
        yield span


def majority_vote_by_pgc(tbl: table.QTable, value_column: str) -> tuple[list[int], list[str]]:
    grouped = tbl.group_by("pgc")
    pgcs: list[int] = []
    values: list[str] = []
    for group in grouped.groups:
        uniq, counts = np.unique(np.asarray(group[value_column], dtype=str), return_counts=True)
        pgcs.append(int(group["pgc"][0]))
        values.append(str(uniq[int(np.argmax(counts))]))
    return pgcs, values


def exclude_compilations_with_primary(tbl: table.QTable) -> table.QTable:
    work = table.QTable(tbl, copy=True)
    is_compilation = np.asarray(work["datatype"]) == enums.DataType.COMPILATION.value
    pgc = np.asarray(work["pgc"])
    has_primary = np.isin(pgc, pgc[~is_compilation])
    return work[~is_compilation | ~has_primary]


def import_summary_rows(
    objects_count: int,
    orphans_count: int,
    *,
    dry_run: bool,
) -> list[tuple[str, int]]:
    if dry_run:
        return [
            ("Objects to be saved", objects_count),
            ("Orphans to be deleted", orphans_count),
        ]
    return [
        ("Objects saved", objects_count),
        ("Orphans deleted", orphans_count),
    ]


class Layer2StorageTask(interface.Task, abc.ABC):
    def __init__(self, logger: structlog.stdlib.BoundLogger) -> None:
        self.log = logger

    def prepare(self, config: interface.Config) -> None:
        self.pg_storage = postgres.PgStorage(config.storage, self.log, enums.PG_ENUM_REGISTRY)
        self.pg_storage.connect()
        self.repository = repository.Repository(self.pg_storage, self.log)
        self.fieldapi_client = fieldapi_client.RequestsFieldAPIClient(
            config.fieldapi.base_url,
            timeout_seconds=config.fieldapi.timeout_seconds,
        )

    def cleanup(self) -> None:
        self.pg_storage.disconnect()


class Layer2CatalogImportTask(Layer2StorageTask, abc.ABC):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        batch_size: int = 100000,
        dry_run: bool = False,
        silent: bool = False,
        since: datetime.datetime | str | None = None,
        cleanup_orphans: bool = True,
    ) -> None:
        super().__init__(logger)
        self.batch_size = batch_size
        self.dry_run = dry_run
        self.silent = silent
        self.since = interface.parse_since(since)
        self.cleanup_orphans = cleanup_orphans
        self.run_start: datetime.datetime | None = None

    def start_run(self, catalog: layer2.Catalog) -> datetime.datetime:
        self.run_start = self.repository.get_database_time()
        if self.since is not None:
            return self.since
        return self.repository.get_last_update_time(catalog)

    def finalize_catalog(self, catalog: layer2.Catalog) -> int:
        orphans_to_delete = 0
        if not self.dry_run:
            self.repository.analyze(layer2.get_catalog_object_type(catalog).table())
        if self.cleanup_orphans:
            orphaned = self.repository.get_orphaned_pgcs([catalog])
            pgcs_to_remove = [pgc for pgcs in orphaned.values() for pgc in pgcs]
            orphans_to_delete = len(pgcs_to_remove)
            if pgcs_to_remove and not self.dry_run:
                self.repository.remove_pgcs([catalog], pgcs_to_remove)

        if not self.dry_run:
            if self.run_start is None:
                raise RuntimeError("start_run must be called before finalize_catalog")
            self.repository.update_last_update_time(self.run_start - WATERMARK_SAFETY_MARGIN, catalog)
            self.repository.prune_pgc_changes()
        return orphans_to_delete
