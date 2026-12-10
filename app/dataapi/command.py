from typing import final

import pydantic
import structlog

from app.dataapi import domain, presentation, repository
from app.lib import commands, config, tracing
from app.lib.storage import enums, postgres
from app.lib.tracing import TracingConfig
from app.lib.web.server import config as server_config
from app.specs import fieldapi as fieldapi_spec

log: structlog.stdlib.BoundLogger = structlog.get_logger()


def _default_storage() -> postgres.PgStorageConfig:
    return postgres.PgStorageConfig.from_env(user="leda_reader")


@final
class DataAPICommand(commands.Command):
    """
    Starts the API server for the data interface of the database. This interface is
    used to obtain the data stored in aggregated catalogs.
    """

    def __init__(self) -> None:
        self.config: Config | None = None
        self.pg_storage: postgres.PgStorage | None = None
        self.app: presentation.Server | None = None

    def prepare(self) -> None:
        self.config = Config()

        tracing.setup_tracing("dataapi", self.config.tracing)

        self.pg_storage = postgres.PgStorage(self.config.storage, log, enums.PG_ENUM_REGISTRY)
        self.pg_storage.connect()

        actions = domain.Actions(
            repo=repository.Repository(self.pg_storage, log),
            fieldapi_client=fieldapi_spec.RequestsFieldAPIClient(
                self.config.fieldapi.base_url,
                timeout_seconds=self.config.fieldapi.timeout_seconds,
            ),
        )

        self.app = presentation.Server(actions, self.config.server, log)

    def run(self) -> None:
        if self.app is None:
            raise RuntimeError("prepare() was not called")
        self.app.run()

    def cleanup(self) -> None:
        if self.pg_storage:
            self.pg_storage.disconnect()


class Config(config.ConfigSettings):
    server: server_config.ServerConfig = pydantic.Field(default_factory=server_config.ServerConfig)
    storage: postgres.PgStorageConfig = pydantic.Field(default_factory=_default_storage)
    fieldapi: fieldapi_spec.FieldAPIConfig = pydantic.Field(default_factory=fieldapi_spec.FieldAPIConfig)
    tracing: TracingConfig = pydantic.Field(default_factory=TracingConfig)
