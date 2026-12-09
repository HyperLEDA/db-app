import datetime
from typing import final

import structlog

from app.tasks import (
    layer2_common,
    layer2_import_corrected_photometry,
    layer2_import_distance,
    layer2_import_geometry,
    layer2_import_morphology,
    layer2_import_objects,
    layer2_import_photometry,
    layer2_import_redshift,
)

CATALOG_TASKS = {
    "objects": layer2_import_objects.Layer2ImportObjectsTask,
    "redshift": layer2_import_redshift.Layer2ImportRedshiftTask,
    "distance": layer2_import_distance.Layer2ImportDistanceTask,
    "morphology": layer2_import_morphology.Layer2ImportMorphologyTask,
    "geometry": layer2_import_geometry.Layer2ImportGeometryTask,
    "photometry": layer2_import_photometry.Layer2ImportPhotometryTask,
    "corrected_photometry": layer2_import_corrected_photometry.Layer2ImportCorrectedPhotometryTask,
}


@final
class Layer2ImportTask(layer2_common.Layer2CatalogImportTask):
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
        return "layer2-import"

    def run(self) -> None:
        for task_cls in CATALOG_TASKS.values():
            task = task_cls(
                logger=self.log,
                batch_size=self.batch_size,
                dry_run=self.dry_run,
                silent=self.silent,
                since=self.since,
                cleanup_orphans=self.cleanup_orphans,
            )
            task.pg_storage = self.pg_storage
            task.repository = self.repository
            task.fieldapi_client = self.fieldapi_client
            task.run()
