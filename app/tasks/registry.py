from typing import Any

import structlog

from app.tasks import (
    interface,
    layer2_import,
    layer2_import_corrected_photometry,
    layer2_import_distance,
    layer2_import_geometry,
    layer2_import_morphology,
    layer2_import_objects,
    layer2_import_photometry,
    layer2_import_redshift,
    layer2_orphan_cleanup,
    refresh_table_stats,
)

tasks: list[type[interface.Task]] = [
    layer2_import.Layer2ImportTask,
    layer2_import_geometry.Layer2ImportGeometryTask,
    layer2_import_morphology.Layer2ImportMorphologyTask,
    layer2_import_objects.Layer2ImportObjectsTask,
    layer2_import_photometry.Layer2ImportPhotometryTask,
    layer2_import_corrected_photometry.Layer2ImportCorrectedPhotometryTask,
    layer2_import_redshift.Layer2ImportRedshiftTask,
    layer2_import_distance.Layer2ImportDistanceTask,
    layer2_orphan_cleanup.Layer2OrphanCleanupTask,
    refresh_table_stats.RefreshTableStatsTask,
]

task_by_name = {task.name(): task for task in tasks}


def get_task(task_name: str, logger: structlog.stdlib.BoundLogger, params: dict[str, Any]) -> interface.Task:
    if task_name not in task_by_name:
        raise ValueError(f"Unknown task: {task_name}")

    params["logger"] = logger

    return task_by_name[task_name](**params)
