import pydantic_settings as settings

from app.lib import config


class ServerConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="SERVER_")

    port: int = 8080
    host: str = "0.0.0.0"
    path_prefix: str = "/api"
    allowed_origins: list[str] = ["*"]
