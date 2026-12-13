import datetime
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any

import structlog
from opentelemetry import trace
from prefect import flow
from prefect.client.schemas.objects import ConcurrencyLimitConfig, ConcurrencyLimitStrategy
from prefect.deployments.runner import RunnerDeployment
from prefect.flows import Flow
from prefect.logging import get_run_logger
from prefect.utilities.callables import ParameterSchema, parameter_schema
from pydantic import BaseModel, Field

from app import tasks
from app.catalogs import layer1
from app.lib import formula, structlog_config, tracing
from app.specs import adminapi as spec
from app.tasks import interface, structured_upload
from app.tasks.crossmatch.task import CrossmatchTask
from app.tasks.select_crossmatch.task import SelectCrossmatchTask
from app.tasks.submit_crossmatch.task import SubmitCrossmatchTask
from app.tasks.submit_crossmatch_manual.task import SubmitCrossmatchManualTask
from app.tasks.submit_crossmatch_v2.task import SubmitCrossmatchV2Task

_tracer = trace.get_tracer("tasks")

LAYER2_TASK_NAMES: tuple[str, ...] = (
    "layer2-import",
    "layer2-import-redshift",
    "layer2-import-distance",
    "layer2-import-morphology",
    "layer2-import-geometry",
    "layer2-import-objects",
    "layer2-import-photometry",
    "layer2-import-corrected-photometry",
    "layer2-orphan-cleanup",
    "refresh-table-stats",
)

# Scheduled runs that outlast their interval would otherwise pile up and compete for disk I/O.
SCHEDULED_CONCURRENCY = ConcurrencyLimitConfig(limit=1, collision_strategy=ConcurrencyLimitStrategy.CANCEL_NEW)

BATCH_SIZE_DESCRIPTION = "Number of distinct PGC objects fetched in a single query"
DRY_RUN_DESCRIPTION = (
    "Calculate all values but do not write them to the database. Useful to test changes in the task itself."
)
SINCE_DESCRIPTION = (
    "If set, aggregate all PGC objects that were updated since that time. "
    "If not set, will use timestamp of the last update."
)
CLEANUP_ORPHANS_DESCRIPTION = (
    "Remove PGC objects that were left without corresponding records. "
    "Useful if any records were deleted or changed PGC numbers since the last update."
)
WRITE_ORPHANS_DESCRIPTION = (
    "If true, remove orphaned PGC objects from layer 2 tables. If false, only report how many orphans would be removed."
)


class Layer2CatalogTaskParams(BaseModel):
    batch_size: int = Field(default=100000, description=BATCH_SIZE_DESCRIPTION)
    dry_run: bool = Field(default=False, description=DRY_RUN_DESCRIPTION)
    since: datetime.datetime | None = Field(default=None, description=SINCE_DESCRIPTION)
    cleanup_orphans: bool = Field(default=True, description=CLEANUP_ORPHANS_DESCRIPTION)


class Layer2OrphanCleanupParams(BaseModel):
    write: bool = Field(default=False, description=WRITE_ORPHANS_DESCRIPTION)


DEFAULT_LAYER2_CATALOG_TASK_PARAMS = Layer2CatalogTaskParams()
DEFAULT_LAYER2_ORPHAN_CLEANUP_PARAMS = Layer2OrphanCleanupParams()


def schedule_env_var(task_name: str) -> str:
    return f"TASK_SCHEDULE_{task_name.upper().replace('-', '_')}"


def cron_from_env(task_name: str, environ: Mapping[str, str] | None = None) -> str | None:
    env: Mapping[str, str] = os.environ if environ is None else environ
    value = env.get(schedule_env_var(task_name), "").strip()
    return value or None


def deployment_job_variables(
    worker: interface.WorkerConfig,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env: Mapping[str, str] = os.environ if environ is None else environ
    job_env = {
        key: value
        for key, value in env.items()
        if key in {"PREFECT_API_URL", "LOG_LEVEL"} or key.startswith(("STORAGE_", "FIELDAPI_", "TRACING_"))
    }
    docker_host = env.get("TASKS_DOCKER_HOST", "").strip()
    if docker_host:
        job_env = {
            key: value.replace("localhost", docker_host).replace("127.0.0.1", docker_host)
            for key, value in job_env.items()
        }
    return {
        "image": worker.image,
        "name": f"{worker.docker_container_prefix}-{{{{ ctx.flow_run.name }}}}",
        "networks": [worker.docker_network],
        "auto_remove": True,
        "image_pull_policy": "IfNotPresent",
        "env": job_env,
        # Image ENTRYPOINT runs the `tasks` CLI; flow containers need Prefect's command instead.
        "container_create_kwargs": {"entrypoint": []},
    }


def _flow_logger() -> structlog.stdlib.BoundLogger:
    log_level = os.getenv("LOG_LEVEL", "info")
    run_logger = get_run_logger()
    # Prefect's flow-run logger defaults above DEBUG; align it with LOG_LEVEL
    # so structlog.debug(...) actually reaches the UI.
    level = getattr(logging, log_level.upper(), logging.INFO)
    if isinstance(run_logger, logging.LoggerAdapter):
        run_logger.logger.setLevel(level)
    else:
        run_logger.setLevel(level)
    return structlog.wrap_logger(
        run_logger,
        processors=structlog_config.PROCESSORS,
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
    )


def _execute_task(task: tasks.Task, span_name: str, span_attributes: Mapping[str, Any]) -> None:
    cfg = tasks.Config()
    tracing.setup_tracing("tasks", cfg.tracing)
    task.prepare(cfg)
    try:
        with _tracer.start_as_current_span(span_name) as span:
            for key, value in span_attributes.items():
                span.set_attribute(key, value)
            task.run()
    finally:
        task.cleanup()
        tracing.flush_tracing()


def run_task(
    task_name: str,
    batch_size: int = 100000,
    dry_run: bool = False,
    since: datetime.datetime | None = None,
    cleanup_orphans: bool = True,
) -> None:
    log = _flow_logger()
    params: dict[str, Any] = {
        "batch_size": int(batch_size),
        "dry_run": bool(dry_run),
        "cleanup_orphans": bool(cleanup_orphans),
    }
    if since is not None:
        params["since"] = since
    task = tasks.get_task(task_name, log, params)
    attributes: dict[str, Any] = {
        "task.name": task_name,
        "task.batch_size": int(batch_size),
        "task.dry_run": bool(dry_run),
        "task.cleanup_orphans": bool(cleanup_orphans),
    }
    if since is not None:
        attributes["task.since"] = since.isoformat()
    _execute_task(task, task_name, attributes)


@flow(
    log_prints=False,
    name="Layer 2 import — redshift",
    description="Aggregates redshifts (cz) from layer 1 into layer 2.",
)
def layer2_import_redshift(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-redshift",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — distance",
    description="Compiles redshift-independent distances and CF4++ redshift distances into layer 2.",
)
def layer2_import_distance(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-distance",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — morphology",
    description="Averages morphological type T and its uncertainties from layer 1 into layer 2.",
)
def layer2_import_morphology(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-morphology",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — geometry",
    description="Compiles optical d25 and half-light ellipses from layer 1 into layer 2.",
)
def layer2_import_geometry(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-geometry",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — photometry",
    description="Averages total magnitudes per band from layer 1 into layer 2.",
)
def layer2_import_photometry(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-photometry",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — corrected photometry",
    description="Corrects layer 2 total magnitudes for Galactic extinction and Bottinelli internal extinction.",
)
def layer2_import_corrected_photometry(
    params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS,
) -> None:
    run_task(
        "layer2-import-corrected-photometry",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import — objects",
    description="Aggregates designation, nature, and ICRS into the main object catalogue, including SFD E(B-V).",
)
def layer2_import_objects(params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS) -> None:
    run_task(
        "layer2-import-objects",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 import (all catalogs)",
    description=(
        "Aggregates objects, redshift, morphology, geometry, and photometry from layer 1 into layer 2, "
        "then corrects photometry for Galactic and internal extinction."
    ),
)
def layer2_import(params: Layer2CatalogTaskParams = DEFAULT_LAYER2_CATALOG_TASK_PARAMS) -> None:
    run_task(
        "layer2-import",
        batch_size=params.batch_size,
        dry_run=params.dry_run,
        since=params.since,
        cleanup_orphans=params.cleanup_orphans,
    )


@flow(
    log_prints=False,
    name="Layer 2 orphan cleanup",
    description="Find and optionally remove PGC objects left without corresponding layer 1 records.",
)
def layer2_orphan_cleanup(
    params: Layer2OrphanCleanupParams = DEFAULT_LAYER2_ORPHAN_CLEANUP_PARAMS,
) -> None:
    log = _flow_logger()
    task = tasks.get_task("layer2-orphan-cleanup", log, {"write": bool(params.write)})
    _execute_task(
        task,
        "layer2-orphan-cleanup",
        {"task.name": "layer2-orphan-cleanup", "task.write": bool(params.write)},
    )


@flow(
    log_prints=False,
    name="Refresh table stats",
    description="Recompute cached progress for rawdata tables modified since the last cache write.",
)
def refresh_table_stats() -> None:
    log = _flow_logger()
    task = tasks.get_task("refresh-table-stats", log, {})
    _execute_task(task, "refresh-table-stats", {"task.name": "refresh-table-stats"})


def run_crossmatch(params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = CrossmatchTask(log, params)
    _execute_task(task, "tasks.crossmatch", {"task.table_name": str(params.get("table_name", ""))})


@flow(
    log_prints=False,
    name="Crossmatch",
    description="Cross-identify records in a layer 0 table against layer 2 objects.",
    validate_parameters=False,
)
def crossmatch(params: dict[str, Any]) -> None:
    run_crossmatch(params)


def run_select_crossmatch(params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = SelectCrossmatchTask(log, params)
    _execute_task(task, "tasks.select_crossmatch", {"task.table_name": str(params.get("table_name", ""))})


@flow(
    log_prints=False,
    name="Select crossmatch",
    description="Collect candidate PGCs for records in a layer 0 table against layer 2 objects.",
    validate_parameters=False,
)
def select_crossmatch(params: dict[str, Any]) -> None:
    run_select_crossmatch(params)


def run_submit_crossmatch(params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = SubmitCrossmatchTask(log, params)
    _execute_task(task, "tasks.submit_crossmatch", {"task.table_name": str(params.get("table_name", ""))})


@flow(
    log_prints=False,
    name="Submit crossmatch",
    validate_parameters=False,
)
def submit_crossmatch(params: dict[str, Any]) -> None:
    run_submit_crossmatch(params)


def run_submit_crossmatch_v2(params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = SubmitCrossmatchV2Task(log, params)
    _execute_task(task, "tasks.submit_crossmatch_v2", {"task.table_name": str(params.get("table_name", ""))})


@flow(
    log_prints=False,
    name="Submit crossmatch v2",
    description="Assign PGCs from crossmatch candidates using a rules engine.",
    validate_parameters=False,
)
def submit_crossmatch_v2(params: dict[str, Any]) -> None:
    run_submit_crossmatch_v2(params)


def run_submit_crossmatch_manual(params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = SubmitCrossmatchManualTask(log, params)
    _execute_task(task, "tasks.submit_crossmatch_manual", {"task.table_name": str(params.get("table_name", ""))})


@flow(
    log_prints=False,
    name="Submit crossmatch manual",
    description="Assign PGCs from a single manual crossmatch choice per record.",
    validate_parameters=False,
)
def submit_crossmatch_manual(params: dict[str, Any]) -> None:
    run_submit_crossmatch_manual(params)


def run_structured_upload(catalog: layer1.Catalog, params: Mapping[str, Any]) -> None:
    log = _flow_logger()
    task = structured_upload.StructuredCatalogUploadTask(log, catalog, params)
    _execute_task(task, "tasks.structured_upload", {"task.catalog": catalog.value})


def _structured_upload_flow(catalog: layer1.Catalog) -> Flow:
    def run_upload(params: dict[str, Any]) -> None:
        run_structured_upload(catalog, params)

    run_upload.__qualname__ = f"structured_upload_{catalog.value}"
    run_upload.__name__ = run_upload.__qualname__
    object_cls = layer1.get_catalog_object_type(catalog)
    return flow(
        log_prints=False,
        name=object_cls.title(),
        description=f"{object_cls.description().strip()}\n\n{formula.expression_syntax_help()}",
        validate_parameters=False,
    )(run_upload)


for _catalog in layer1.Catalog:
    globals()[f"structured_upload_{_catalog.value}"] = _structured_upload_flow(_catalog)


FLOWS_BY_NAME: dict[str, Flow] = {
    "layer2-import": layer2_import,
    "layer2-import-redshift": layer2_import_redshift,
    "layer2-import-distance": layer2_import_distance,
    "layer2-import-morphology": layer2_import_morphology,
    "layer2-import-geometry": layer2_import_geometry,
    "layer2-import-objects": layer2_import_objects,
    "layer2-import-photometry": layer2_import_photometry,
    "layer2-import-corrected-photometry": layer2_import_corrected_photometry,
    "layer2-orphan-cleanup": layer2_orphan_cleanup,
    "refresh-table-stats": refresh_table_stats,
    "crossmatch": crossmatch,
    "select-crossmatch": select_crossmatch,
    "submit-crossmatch": submit_crossmatch,
    "submit-crossmatch-v2": submit_crossmatch_v2,
    "submit-crossmatch-manual": submit_crossmatch_manual,
}


def build_deployments(
    worker: interface.WorkerConfig,
    environ: Mapping[str, str] | None = None,
    catalog_schemas: Sequence[spec.CatalogSchema] = (),
) -> list[RunnerDeployment]:
    job_variables = deployment_job_variables(worker, environ)
    deployments: list[RunnerDeployment] = []
    for task_name in LAYER2_TASK_NAMES:
        flow_fn = FLOWS_BY_NAME[task_name]
        cron = cron_from_env(task_name, environ)
        if cron is None:
            deployments.append(
                flow_fn.to_deployment(
                    name=task_name,
                    work_pool_name=worker.work_pool_name,
                    job_variables=job_variables,
                )
            )
        else:
            deployments.append(
                flow_fn.to_deployment(
                    name=task_name,
                    cron=cron,
                    concurrency_limit=SCHEDULED_CONCURRENCY,
                    work_pool_name=worker.work_pool_name,
                    job_variables=job_variables,
                )
            )
    for schema in catalog_schemas:
        deployments.append(_catalog_deployment(schema, environ, worker.work_pool_name, job_variables))
    deployments.append(_crossmatch_deployment(worker.work_pool_name, job_variables))
    deployments.append(_select_crossmatch_deployment(worker.work_pool_name, job_variables))
    deployments.append(_submit_crossmatch_deployment(worker.work_pool_name, job_variables))
    deployments.append(_submit_crossmatch_v2_deployment(worker.work_pool_name, job_variables))
    deployments.append(_submit_crossmatch_manual_deployment(worker.work_pool_name, job_variables))
    return deployments


def _crossmatch_deployment(work_pool_name: str, job_variables: dict[str, Any]) -> RunnerDeployment:
    deployment = crossmatch.to_deployment(
        name="crossmatch",
        enforce_parameter_schema=True,
        work_pool_name=work_pool_name,
        job_variables=job_variables,
    )
    deployment._parameter_openapi_schema = _openapi_for_params(spec.CrossmatchParams)  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError("parameter schema for crossmatch is empty")
    return deployment


def _select_crossmatch_deployment(work_pool_name: str, job_variables: dict[str, Any]) -> RunnerDeployment:
    deployment = select_crossmatch.to_deployment(
        name="select-crossmatch",
        enforce_parameter_schema=True,
        work_pool_name=work_pool_name,
        job_variables=job_variables,
    )
    deployment._parameter_openapi_schema = _openapi_for_params(spec.SelectCrossmatchParams)  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError("parameter schema for select-crossmatch is empty")
    return deployment


def _submit_crossmatch_deployment(work_pool_name: str, job_variables: dict[str, Any]) -> RunnerDeployment:
    deployment = submit_crossmatch.to_deployment(
        name="submit-crossmatch",
        enforce_parameter_schema=True,
        work_pool_name=work_pool_name,
        job_variables=job_variables,
    )
    deployment._parameter_openapi_schema = _openapi_for_params(spec.SubmitCrossmatchParams)  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError("parameter schema for submit-crossmatch is empty")
    return deployment


def _submit_crossmatch_v2_deployment(work_pool_name: str, job_variables: dict[str, Any]) -> RunnerDeployment:
    deployment = submit_crossmatch_v2.to_deployment(
        name="submit-crossmatch-v2",
        enforce_parameter_schema=True,
        work_pool_name=work_pool_name,
        job_variables=job_variables,
    )
    deployment._parameter_openapi_schema = _openapi_for_params(spec.SubmitCrossmatchV2Params)  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError("parameter schema for submit-crossmatch-v2 is empty")
    return deployment


def _submit_crossmatch_manual_deployment(work_pool_name: str, job_variables: dict[str, Any]) -> RunnerDeployment:
    deployment = submit_crossmatch_manual.to_deployment(
        name="submit-crossmatch-manual",
        enforce_parameter_schema=True,
        work_pool_name=work_pool_name,
        job_variables=job_variables,
    )
    deployment._parameter_openapi_schema = _openapi_for_params(spec.SubmitCrossmatchManualParams)  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError("parameter schema for submit-crossmatch-manual is empty")
    return deployment


def _catalog_deployment(
    schema: spec.CatalogSchema,
    environ: Mapping[str, str] | None,
    work_pool_name: str,
    job_variables: dict[str, Any],
) -> RunnerDeployment:
    flow_fn: Flow = globals()[f"structured_upload_{schema.catalog}"]
    name = f"upload-{schema.catalog}"
    cron = cron_from_env(name, environ)
    if cron is None:
        deployment = flow_fn.to_deployment(
            name=name,
            enforce_parameter_schema=True,
            work_pool_name=work_pool_name,
            job_variables=job_variables,
        )
    else:
        deployment = flow_fn.to_deployment(
            name=name,
            cron=cron,
            enforce_parameter_schema=True,
            concurrency_limit=SCHEDULED_CONCURRENCY,
            work_pool_name=work_pool_name,
            job_variables=job_variables,
        )
    parameter_schema_doc = _openapi_for_params(structured_upload.build_catalog_params_model(schema))
    deployment._parameter_openapi_schema = parameter_schema_doc  # noqa: SLF001
    if not deployment._parameter_openapi_schema.properties:  # noqa: SLF001
        raise RuntimeError(f"parameter schema for {name} is empty")
    return deployment


def _openapi_for_params(model: type[BaseModel]) -> ParameterSchema:
    def accept(params: Any) -> None:
        del params

    accept.__annotations__["params"] = model
    return parameter_schema(accept)
