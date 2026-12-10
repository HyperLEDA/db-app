from typing import final

import pydantic
import structlog

from app.fieldapi import config as fieldapi_config
from app.fieldapi import domain, presentation
from app.fieldapi.providers import registry
from app.lib import commands, config, tracing
from app.lib.tracing import TracingConfig
from app.lib.web.server import config as server_config

log: structlog.stdlib.BoundLogger = structlog.get_logger()


def _default_server() -> server_config.ServerConfig:
    return server_config.ServerConfig(port=8082)


class Config(config.ConfigSettings):
    server: server_config.ServerConfig = pydantic.Field(default_factory=_default_server)
    datasets: fieldapi_config.DatasetsConfig = pydantic.Field(default_factory=fieldapi_config.DatasetsConfig)
    tracing: TracingConfig = pydantic.Field(default_factory=TracingConfig)


@final
class FieldAPICommand(commands.Command):
    def __init__(self) -> None:
        self.dataset_registry: registry.DatasetRegistry | None = None
        self.app: presentation.Server | None = None

    def prepare(self) -> None:
        cfg = Config()

        tracing.setup_tracing("fieldapi", cfg.tracing)

        self.dataset_registry = registry.DatasetRegistry.from_config(
            cfg.datasets.data_dir,
            cfg.datasets.enabled,
        )

        actions = domain.Actions(self.dataset_registry)
        self.app = presentation.Server(
            actions,
            cfg.server,
            log,
            auth_enabled=False,
        )

    def run(self) -> None:
        if self.app is None:
            raise RuntimeError("server was not prepared")
        self.app.run()

    def cleanup(self) -> None:
        self.dataset_registry = None
        self.app = None
