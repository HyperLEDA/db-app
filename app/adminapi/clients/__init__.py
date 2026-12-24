from unittest import mock

from astroquery import nasa_ads as ads
from astroquery import vizier

from app.adminapi.clients.prefect import PrefectClient
from app.adminapi.clients.tasks_preview import TasksPreviewClient

__all__ = [
    "Clients",
    "PrefectClient",
    "TasksPreviewClient",
    "get_mock_clients",
]


class Clients:
    def __init__(
        self,
        ads_token: str,
        prefect_api_url: str,
        *,
        tasks_preview_base_url: str = "http://tasks-worker:8083",
        tasks_preview_token: str = "",
        tasks_preview_timeout_seconds: float = 120.0,
    ) -> None:
        self.ads = ads.ADSClass()
        self.ads.SERVER = "https://api.scixplorer.org"
        self.ads.QUERY_SIMPLE_URL = self.ads.SERVER + self.ads.QUERY_SIMPLE_PATH
        self.ads.TOKEN = ads_token
        self.ads.ADS_FIELDS = ["bibcode", "title", "author", "pubdate"]

        self.vizier = vizier.VizierClass()
        self.vizier.TIMEOUT = 30

        self.prefect = PrefectClient(prefect_api_url)
        self.tasks_preview = TasksPreviewClient(
            tasks_preview_base_url,
            tasks_preview_token,
            tasks_preview_timeout_seconds,
        )


def get_mock_clients() -> Clients:
    c = Clients(ads_token="test", prefect_api_url="http://localhost:4200/api")
    c.ads = mock.MagicMock()
    c.vizier = mock.MagicMock()
    c.prefect = mock.MagicMock()
    c.tasks_preview = mock.MagicMock()
    return c
