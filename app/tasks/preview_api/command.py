import os
from typing import final

import structlog

from app.lib import commands, tracing
from app.lib.storage import enums, postgres
from app.tasks import repository
from app.tasks.preview_api import config as preview_config
from app.tasks.preview_api.api import TasksPreviewAPI
from app.tasks.preview_api.server import Server

log: structlog.stdlib.BoundLogger = structlog.get_logger()


@final
class TasksPreviewAPICommand(commands.Command):
    def __init__(self) -> None:
        self.pg_storage: postgres.PgStorage | None = None
        self.app: Server | None = None

    @classmethod
    def help(cls) -> str:
        return """
            Starts the tasks preview HTTP API on loopback for local debugging
            and SDK generation. Does not start the Prefect worker.
        """

    def prepare(self) -> None:
        cfg = preview_config.PreviewAPIConfig()
        if os.environ.get("TASKS_PREVIEW_BIND_LOOPBACK", "1") == "1":
            cfg.server.host = "127.0.0.1"
        postgres.apply(cfg.storage)
        tracing.setup_tracing("tasks-preview", cfg.tracing)

        self.pg_storage = postgres.PgStorage(cfg.storage, log, enums.PG_ENUM_REGISTRY)
        self.pg_storage.connect()
        repo = repository.Repository(self.pg_storage, log)
        api = TasksPreviewAPI(repo, log)
        self.app = Server(
            api,
            cfg.server,
            log,
            auth_enabled=cfg.auth_enabled,
            internal_token=cfg.internal_token,
        )

    def run(self) -> None:
        if self.app is None:
            raise RuntimeError("prepare() was not called")
        self.app.run()

    def cleanup(self) -> None:
        if self.pg_storage:
            self.pg_storage.disconnect()
