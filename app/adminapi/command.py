from typing import final

import pydantic
import pydantic_settings as settings
import structlog

from app.adminapi import clients, domain, presentation, repository
from app.lib import audit, commands, config, tracing
from app.lib.storage import enums, postgres
from app.lib.tracing import TracingConfig
from app.lib.web.server import config as server_config

log: structlog.stdlib.BoundLogger = structlog.get_logger()


def _default_server() -> server_config.ServerConfig:
    return server_config.ServerConfig(path_prefix="/admin/api")


@final
class AdminAPICommand(commands.Command):
    """
    Starts the API server for the admin interface of the database.
    """

    def __init__(self) -> None:
        self.pg_storage: postgres.PgStorage | None = None
        self.app: presentation.Server | None = None

    def prepare(self) -> None:
        cfg = Config()
        postgres.apply(cfg.storage)

        tracing.setup_tracing("adminapi", cfg.tracing)

        self.pg_storage = postgres.PgStorage(cfg.storage, log, enums.PG_ENUM_REGISTRY)
        self.pg_storage.connect()

        action_recorder: audit.ActionRecorder = (
            audit.PostgresActionRecorder(self.pg_storage) if cfg.auth_enabled else audit.NoopActionRecorder()
        )

        repo = repository.Repository(self.pg_storage, log)

        actions = domain.Actions(
            repo=repo,
            clients=clients.Clients(
                cfg.clients.ads_token,
                cfg.prefect.api_url,
                tasks_preview_base_url=cfg.tasks_preview.base_url,
                tasks_preview_token=cfg.tasks_preview.token,
                tasks_preview_timeout_seconds=cfg.tasks_preview.timeout_seconds,
            ),
        )

        self.app = presentation.Server(
            actions,
            cfg.server,
            log,
            action_recorder,
            auth_enabled=cfg.auth_enabled,
        )

    def run(self) -> None:
        if self.app is None:
            raise RuntimeError("prepare() was not called")
        self.app.run()

    def cleanup(self) -> None:
        if self.pg_storage:
            self.pg_storage.disconnect()


class ClientsConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="CLIENTS_")

    ads_token: str

    @classmethod
    def from_env(cls, **overrides: object) -> ClientsConfig:
        return cls(**overrides)


class PrefectConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="PREFECT_")

    api_url: str = "http://localhost:4200/api"


class TasksPreviewConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="TASKS_PREVIEW_")

    base_url: str = "http://tasks-worker:8083"
    token: str = ""
    timeout_seconds: float = 120.0


class Config(config.ConfigSettings):
    server: server_config.ServerConfig = pydantic.Field(default_factory=_default_server)
    storage: postgres.PgStorageConfig = pydantic.Field(default_factory=postgres.PgStorageConfig.from_env)
    clients: ClientsConfig = pydantic.Field(default_factory=ClientsConfig.from_env)
    prefect: PrefectConfig = pydantic.Field(default_factory=PrefectConfig)
    tasks_preview: TasksPreviewConfig = pydantic.Field(default_factory=TasksPreviewConfig)
    auth_enabled: bool = True
    tracing: TracingConfig = pydantic.Field(default_factory=TracingConfig)
