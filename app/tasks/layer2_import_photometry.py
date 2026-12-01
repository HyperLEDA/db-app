import datetime
from typing import final

import numpy as np
import structlog
from astropy import table

from app.catalogs import layer2
from app.lib import containers
from app.lib.storage import enums
from app.tasks import layer2_common, logging

DEFAULT_E_MAG = 0.3

_EMPTY = {"pgc": [], "band": [], "mag": [], "e_mag": []}


def _without_compilations_that_have_primary(tbl: table.QTable) -> table.QTable:
    datatype = np.asarray(tbl["datatype"])
    is_compilation = datatype == enums.DataType.COMPILATION.value
    if not np.any(is_compilation):
        return tbl

    pgc = np.asarray(tbl["pgc"], dtype=np.int64)
    _, band_codes = np.unique(np.asarray(tbl["band"], dtype=str), return_inverse=True)
    key = pgc * np.int64(int(band_codes.max()) + 1) + band_codes.astype(np.int64)
    has_primary = np.isin(key, key[~is_compilation])
    return tbl[~is_compilation | ~has_primary]


def _errors(column: table.Column) -> np.ndarray:
    values = np.ma.filled(np.ma.asarray(column, dtype=float), np.nan).astype(float, copy=False)
    invalid = ~np.isfinite(values)
    if not np.any(invalid):
        return values
    filled = np.array(values, dtype=float, copy=True)
    filled[invalid] = DEFAULT_E_MAG
    return filled


def _average_by_pgc_band(pgc: np.ndarray, band: np.ndarray, mag: np.ndarray, err: np.ndarray) -> table.QTable:
    band_labels, band_codes = np.unique(np.asarray(band, dtype=str), return_inverse=True)
    order = np.lexsort((band_codes, pgc))
    pgc_sorted = pgc[order]
    band_sorted = band_codes[order]
    weight = 1.0 / err[order] ** 2
    weighted_mag = mag[order] * weight
    change = np.empty(len(order), dtype=bool)
    change[0] = True
    if len(order) > 1:
        change[1:] = (pgc_sorted[1:] != pgc_sorted[:-1]) | (band_sorted[1:] != band_sorted[:-1])
    starts = np.flatnonzero(change)
    sum_weight = np.add.reduceat(weight, starts)
    return table.QTable(
        {
            "pgc": pgc_sorted[starts],
            "band": band_labels[band_sorted[starts]],
            "mag": np.add.reduceat(weighted_mag, starts) / sum_weight,
            "e_mag": sum_weight**-0.5,
        }
    )


def aggregate_photometry(tbl: table.QTable) -> table.QTable:
    if len(tbl) == 0:
        return table.QTable(_EMPTY)

    kept = _without_compilations_that_have_primary(tbl)
    if len(kept) == 0:
        return table.QTable(_EMPTY)

    return _average_by_pgc_band(
        np.asarray(kept["pgc"], dtype=np.int64),
        np.asarray(kept["band"], dtype=str),
        np.asarray(kept["mag"], dtype=float),
        _errors(kept["e_mag"]),
    )


@final
class Layer2ImportPhotometryTask(layer2_common.Layer2CatalogImportTask):
    def __init__(
        self,
        logger: structlog.stdlib.BoundLogger,
        batch_size: int = 100000,
        dry_run: bool = False,
        silent: bool = False,
        since: datetime.datetime | str | None = None,
        cleanup_orphans: bool = True,
    ) -> None:
        super().__init__(
            logger,
            batch_size=batch_size,
            dry_run=dry_run,
            silent=silent,
            since=since,
            cleanup_orphans=cleanup_orphans,
        )

    @classmethod
    def name(cls) -> str:
        return "layer2-import-photometry"

    def run(self) -> None:
        last_update_dt = self.start_run(layer2.Catalog.PHOTOMETRY__TOTAL)

        self.log.info(
            "Starting Layer 2 photometry import",
            last_update=last_update_dt.ctime(),
            dry_run=self.dry_run,
            cleanup_orphans=self.cleanup_orphans,
        )

        objects_to_save = 0
        for offset, tbl in containers.read_batches(
            self.repository.get_new_photometry_records,
            lambda data: len(data) == 0,
            0,
            lambda d, _: int(d["pgc"][-1]),
            last_update_dt,
            batch_size=self.batch_size,
        ):
            with layer2_common.trace_batch(self.name(), offset=offset, input_size=len(tbl)) as span:
                agg = aggregate_photometry(tbl)
                saved = len(agg)
                objects_to_save += saved
                if not self.dry_run:
                    pgcs = [int(pgc) for pgc in np.unique(np.asarray(tbl["pgc"]))]
                    self.repository.save("layer2.photometry_total", agg, delete_pgcs=pgcs)
                span.set_attribute("batch.objects_saved", saved)
                span.set_attribute("batch.total_processed", objects_to_save)
            self.log.info(
                "Processed batch",
                last_pgc=offset,
                batch_size=len(tbl),
                total_processed=objects_to_save,
            )

        orphans_to_delete = self.finalize_catalog(layer2.Catalog.PHOTOMETRY__TOTAL)
        self.log.info("Layer 2 photometry import completed", last_update=last_update_dt.ctime())

        if not self.silent:
            logging.print_table(
                ("Description", "Count"),
                layer2_common.import_summary_rows(objects_to_save, orphans_to_delete, dry_run=self.dry_run),
            )
