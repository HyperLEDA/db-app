import pydantic
import pydantic_settings as settings

from app.lib import config
from app.lib.storage import postgres
from app.lib.tracing import TracingConfig
from app.lib.web.server import config as server_config


def _default_server() -> server_config.ServerConfig:
    return server_config.ServerConfig(path_prefix="/tasks/api", port=8083)


class PreviewAPIConfig(config.ConfigSettings):
    server: server_config.ServerConfig = pydantic.Field(default_factory=_default_server)
    storage: postgres.PgStorageConfig = pydantic.Field(default_factory=postgres.PgStorageConfig.from_env)
    auth_enabled: bool = True
    internal_token: str = pydantic.Field(default="", validation_alias="TASKS_PREVIEW_INTERNAL_TOKEN")
    tracing: TracingConfig = pydantic.Field(default_factory=TracingConfig)

    model_config = settings.SettingsConfigDict(env_nested_delimiter="__")
