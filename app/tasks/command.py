import os
import pathlib
import pwd
import signal
import subprocess
import sys
import threading
from typing import final

import anyio
import structlog
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.deployments.runner import RunnerDeployment
from prefect_docker.worker import DockerWorker

from app.lib import commands, tracing
from app.lib.storage import enums, postgres
from app.tasks import flows, interface, repository, structured_upload

log: structlog.stdlib.BoundLogger = structlog.get_logger()

_HTTP_DRAIN_SECONDS = 15
_HTTP_MODULE = "app.tasks.preview_api.http_main"


def _ensure_work_pool(worker: interface.WorkerConfig) -> None:
    with get_client(sync_client=True) as client:
        client.create_work_pool(
            WorkPoolCreate(
                name=worker.work_pool_name,
                type="docker",
                base_job_template=DockerWorker.get_default_base_job_template(),
                concurrency_limit=worker.work_pool_concurrency,
            ),
            overwrite=True,
        )


async def _run_worker(work_pool_name: str) -> None:
    async with DockerWorker(work_pool_name=work_pool_name) as worker:
        await worker.start()


def _apply_deployments(deployments: list[RunnerDeployment]) -> None:
    for deployment in deployments:
        deployment.apply()


def _preview_api_enabled() -> bool:
    return os.environ.get("TASKS_PREVIEW_API_ENABLED", "false").lower() in {"1", "true", "yes"}


def _http_child_user() -> tuple[int, int] | None:
    user_name = os.environ.get("TASKS_PREVIEW_HTTP_USER", "nobody")
    try:
        entry = pwd.getpwnam(user_name)
        return entry.pw_uid, entry.pw_gid
    except KeyError:
        return None


def _http_child_env() -> dict[str, str]:
    allowed = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TZ",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
    }
    prefixes = (
        "PG",
        "POSTGRES",
        "SERVER_",
        "TASKS_PREVIEW_",
        "OTEL_",
        "TRACING_",
    )
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in allowed or key.startswith(prefixes):
            env[key] = value
    env.setdefault("SERVER_PORT", "8083")
    env.setdefault("SERVER_PATH_PREFIX", "/tasks/api")
    env.setdefault("SERVER_HOST", "0.0.0.0")
    env["TASKS_PREVIEW_VERIFY_NO_DOCKER"] = "1"
    env["TASKS_PREVIEW_BIND_LOOPBACK"] = "0"
    return env


def _close_inherited_docker_fds() -> None:
    for fd in range(3, 64):
        try:
            path = str(pathlib.Path(f"/proc/self/fd/{fd}").readlink())
        except OSError:
            continue
        if "docker.sock" in path:
            try:
                os.close(fd)
            except OSError:
                pass


def _start_http_child() -> subprocess.Popen[bytes]:
    credentials = _http_child_user()

    def _preexec() -> None:
        if credentials is not None:
            uid, gid = credentials
            os.setgid(gid)
            os.setgroups([])
            os.setuid(uid)
        _close_inherited_docker_fds()

    return subprocess.Popen(
        [sys.executable, "-m", _HTTP_MODULE],
        env=_http_child_env(),
        pass_fds=(),
        preexec_fn=_preexec,
        start_new_session=True,
    )


def _terminate_http(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=_HTTP_DRAIN_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@final
class TasksWorkerCommand(commands.Command):
    def __init__(self) -> None:
        self.worker: interface.WorkerConfig | None = None
        self.deployments: list[RunnerDeployment] = []
        self._http: subprocess.Popen[bytes] | None = None
        self._stopping = False

    @classmethod
    def help(cls) -> str:
        return """
            Registers layer2 Prefect deployments on the Docker work pool
            and starts a worker. Schedules are read from TASK_SCHEDULE_*
            environment variables (cron expressions; empty or unset means
            manual runs only). When TASKS_PREVIEW_API_ENABLED is true,
            also supervises the preview HTTP API child process.
        """

    def prepare(self) -> None:
        cfg = interface.Config()
        postgres.apply(cfg.storage)
        self.worker = interface.WorkerConfig.from_env()
        tracing.setup_tracing("tasks", cfg.tracing)
        storage = postgres.PgStorage(cfg.storage, structlog.get_logger(), enums.PG_ENUM_REGISTRY)
        storage.connect()
        try:
            repo = repository.Repository(storage, structlog.get_logger())
            catalog_schemas = structured_upload.build_catalog_schemas(repo)
        finally:
            storage.disconnect()
        self.deployments = flows.build_deployments(
            worker=self.worker,
            catalog_schemas=catalog_schemas,
        )

    def run(self) -> None:
        if self.worker is None:
            raise RuntimeError("prepare() was not called")
        _ensure_work_pool(self.worker)
        _apply_deployments(self.deployments)

        if _preview_api_enabled():
            self._http = _start_http_child()
            log.info("started tasks preview HTTP child", pid=self._http.pid)
            watcher = threading.Thread(target=self._watch_http_child, daemon=True)
            watcher.start()

        def _on_signal(_signum: int, _frame: object) -> None:
            self._stopping = True
            if self._http is not None:
                _terminate_http(self._http)

        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)

        try:
            anyio.run(_run_worker, self.worker.work_pool_name)
        finally:
            self._stopping = True
            if self._http is not None:
                _terminate_http(self._http)

    def _watch_http_child(self) -> None:
        if self._http is None:
            return
        code = self._http.wait()
        if not self._stopping:
            log.error("preview HTTP child exited unexpectedly", code=code)
            os.kill(os.getpid(), signal.SIGTERM)
            raise SystemExit(f"preview HTTP child exited unexpectedly with code {code}")

    def cleanup(self) -> None:
        self._stopping = True
        if self._http is not None and self._http.poll() is None:
            _terminate_http(self._http)
