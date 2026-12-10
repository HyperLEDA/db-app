import datetime
from typing import final

import numpy as np
import structlog
from astropy import table
from astropy import units as u

from app.catalogs import layer2
from app.lib.physics import photometry as phys
from app.tasks import layer2_common, logging

_MAG_MIN = u.Quantity(-5.0, u.Unit("mag"))
_MAG_MAX = u.Quantity(40.0, u.Unit("mag"))
_E_MAG_MIN = u.Quantity(0.0, u.Unit("mag"))
_E_MAG_MAX = u.Quantity(20.0, u.Unit("mag"))

_EMPTY = {"pgc": [], "band": [], "mag": [], "e_mag": []}


def correct_photometry(tbl: table.QTable) -> table.QTable:
    if len(tbl) == 0:
        return table.QTable(_EMPTY)

    corrected = phys.correct_photometry(
        tbl["mag"],
        tbl["ebv"],
        tbl["a_ebv"],
        tbl["t"],
        tbl["a25"],
        tbl["b25"],
    )
    e_mag = tbl["e_mag"]
    keep = (
        np.isfinite(corrected)
        & (corrected > _MAG_MIN)
        & (corrected < _MAG_MAX)
        & (e_mag > _E_MAG_MIN)
        & (e_mag < _E_MAG_MAX)
    )
    if not np.any(keep):
        return table.QTable(_EMPTY)

    return table.QTable(
        {
            "pgc": np.asarray(tbl["pgc"], dtype=np.int64)[keep],
            "band": np.asarray(tbl["band"], dtype=str)[keep],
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
