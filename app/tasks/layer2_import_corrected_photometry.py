import datetime
import math
from typing import final

import numpy as np
import structlog
from astropy import table

from app.catalogs import layer2
from app.tasks import layer2_common, logging

LANDOLT_B_A_EBV = 3.626
_C = 0.04
_MAG_MIN = -5.0
_MAG_MAX = 40.0
_E_MAG_MIN = 0.0
_E_MAG_MAX = 20.0

_EMPTY = {"pgc": [], "band": [], "mag": [], "e_mag": []}


def bottinelli_ai(t: float | None, a25: float | None, b25: float | None) -> float | None:
    if (
        t is None
        or a25 is None
        or b25 is None
        or not math.isfinite(t)
        or not math.isfinite(a25)
        or not math.isfinite(b25)
    ):
        return None
    if a25 <= 0 or b25 <= 0:
        return None
    if t < -5.0:
        return 0.0
    ak1 = min(1.0, 0.754 * 10 ** (-0.2 * t))
    ak2 = 0.12 - 0.007 * t if t < 0.0 else 0.094
    ratio = a25 / b25
    exponent = 2.0 * _C * ((1.0 / (5.0 * ak2)) + 1.0) - 1.0
    argument = ak1 + (1.0 - ak1) * ratio**exponent
    if argument <= 0.0:
        return 0.0
    return max(0.0, -2.5 * math.log10(argument))


def _as_float(column: table.Column) -> np.ndarray:
    return np.ma.filled(np.ma.asarray(column, dtype=float), np.nan).astype(float, copy=False)


def correct_photometry(tbl: table.QTable) -> table.QTable:
    if len(tbl) == 0:
        return table.QTable(_EMPTY)

    ebv = _as_float(tbl["ebv"])
    a_ebv = _as_float(tbl["a_ebv"])
    mag = _as_float(tbl["mag"])
    keep = np.isfinite(ebv) & np.isfinite(a_ebv) & np.isfinite(mag)
    if not np.any(keep):
        return table.QTable(_EMPTY)

    t = _as_float(tbl["t"])
    a25 = _as_float(tbl["a25"])
    b25 = _as_float(tbl["b25"])
    ai_b = np.full(len(tbl), np.nan, dtype=float)
    for index in np.flatnonzero(keep):
        ai = bottinelli_ai(
            None if not np.isfinite(t[index]) else float(t[index]),
            None if not np.isfinite(a25[index]) else float(a25[index]),
            None if not np.isfinite(b25[index]) else float(b25[index]),
        )
        if ai is not None:
            ai_b[index] = ai

    keep &= np.isfinite(ai_b)
    if not np.any(keep):
        return table.QTable(_EMPTY)

    corrected = mag - a_ebv * ebv - ai_b * a_ebv / LANDOLT_B_A_EBV
    e_mag = _as_float(tbl["e_mag"])
    keep &= (corrected > _MAG_MIN) & (corrected < _MAG_MAX) & (e_mag > _E_MAG_MIN) & (e_mag < _E_MAG_MAX)
    if not np.any(keep):
        return table.QTable(_EMPTY)

    bands = np.asarray(tbl["band"], dtype=str)
    pgcs = np.asarray(tbl["pgc"], dtype=np.int64)
    return table.QTable(
        {
            "pgc": pgcs[keep],
            "band": bands[keep],
            "mag": corrected[keep],
            "e_mag": e_mag[keep],
        }
    )


@final
class Layer2ImportCorrectedPhotometryTask(layer2_common.Layer2CatalogImportTask):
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
        return "layer2-import-corrected-photometry"

    def run(self) -> None:
        last_update_dt = self.start_run(layer2.Catalog.CORRECTED_PHOTOMETRY)

        self.log.info(
            "Starting Layer 2 corrected photometry import",
            last_update=last_update_dt.ctime(),
            dry_run=self.dry_run,
            cleanup_orphans=self.cleanup_orphans,
        )

        objects_to_save = 0
        for offset, tbl in self.repository.iter_corrected_photometry_batches(
            last_update_dt,
            batch_size=self.batch_size,
        ):
            with layer2_common.trace_batch(self.name(), offset=offset, input_size=len(tbl)) as span:
                corrected = correct_photometry(tbl)
                saved = len(corrected)
                objects_to_save += saved
                if not self.dry_run:
                    pgcs = np.unique(np.asarray(tbl["pgc"], dtype=np.int64)).tolist()
                    self.repository.save("layer2.corrected_photometry", corrected, delete_pgcs=pgcs)
                span.set_attribute("batch.objects_saved", saved)
                span.set_attribute("batch.total_processed", objects_to_save)
            self.log.info(
                "Processed batch",
                last_pgc=offset,
                batch_size=len(tbl),
                total_processed=objects_to_save,
            )

        orphans_to_delete = self.finalize_catalog(layer2.Catalog.CORRECTED_PHOTOMETRY)
        self.log.info("Layer 2 corrected photometry import completed", last_update=last_update_dt.ctime())

        if not self.silent:
            logging.print_table(
                ("Description", "Count"),
                layer2_common.import_summary_rows(objects_to_save, orphans_to_delete, dry_run=self.dry_run),
            )
