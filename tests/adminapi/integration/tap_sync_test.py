import psycopg
import pytest
import structlog
from starlette import testclient

from app.adminapi import clients, domain, repository
from app.adminapi.presentation.server import Server
from app.lib import audit
from app.lib.web import server
from tests.lib.postgres import PostgresTestStorage

pytestmark = pytest.mark.usefixtures("cleared_pg_storage")


@pytest.fixture
def client(cleared_pg_storage: PostgresTestStorage) -> testclient.TestClient:
    pg = cleared_pg_storage.get_storage()
    log = structlog.get_logger()
    actions = domain.Actions(
        repo=repository.Repository(pg, log),
        clients=clients.Clients(ads_token="test", prefect_api_url="http://localhost:4200/api"),
    )
    cfg = server.ServerConfig(host="127.0.0.1", port=0, path_prefix="/admin/api")
    return testclient.TestClient(
        Server(
            actions,
            cfg,
            log,
            audit.NoopActionRecorder(),
            auth_enabled=False,
        ).app
    )


def test_tap_sync_basic(client: testclient.TestClient) -> None:
    response = client.get(
        "/admin/api/v1/tap/sync",
        params={
            "query": "SELECT type_name, objclass, description FROM nature.object_type ORDER BY type_name LIMIT 1",
        },
    )
    assert response.status_code == 200
    table = response.json()["data"]["resource"]["table"]
    col_names = [c["name"] for c in table["columns"]]
    assert col_names == ["type_name", "objclass", "description"]
    type_name_col = table["columns"][0]
    assert type_name_col["datatype"] == "char"
    assert type_name_col["arraysize"] == "*"
    assert len(table["data"]) == 1
    assert len(table["data"][0]) == 3


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(
            "SELECT type_name FROM nature.object_type ORDER BY type_name",
            id="maxrec",
        ),
        pytest.param(
            "SELECT type_name FROM nature.object_type ORDER BY type_name --",
            id="maxrec_not_bypassed_by_line_comment",
        ),
    ],
)
def test_tap_sync_respects_maxrec(client: testclient.TestClient, query: str) -> None:
    response = client.get(
        "/admin/api/v1/tap/sync",
        params={"query": query, "maxrec": 2},
    )
    assert response.status_code == 200
    table = response.json()["data"]["resource"]["table"]
    assert len(table["data"]) == 2


@pytest.mark.parametrize(
    ("params", "message_substring"),
    [
        pytest.param(
            {
                "query": ("SELECT type_name FROM nature.object_type ORDER BY type_name) AS _tap_sync LIMIT 10000 /*"),
                "maxrec": 2,
            },
            None,
            id="maxrec_not_bypassed_by_unterminated_block_comment",
        ),
        pytest.param(
            {
                "query": (
                    "SELECT type_name FROM nature.object_type LIMIT 1; SELECT type_name FROM nature.object_type LIMIT 1"
                ),
            },
            None,
            id="rejects_semicolon_separated_queries",
        ),
        pytest.param(
            {
                "query": "SELECT type_name FROM nature.object_type ORDER BY type_name",
                "maxrec": 501,
            },
            None,
            id="rejects_maxrec_over_500",
        ),
        pytest.param(
            {"query": "SELECT * FROM definitely_not_a_table"},
            "definitely_not_a_table",
            id="rejects_invalid_sql",
        ),
        pytest.param(
            {
                "query": (
                    "WITH inserted AS ("
                    "INSERT INTO common.bib (year, author, title) VALUES (2000, ARRAY['x'], 'y') RETURNING *"
                    ") SELECT * FROM inserted"
                ),
            },
            None,
            id="rejects_insert",
        ),
    ],
)
def test_tap_sync_rejects_invalid_request(
    client: testclient.TestClient,
    params: dict[str, object],
    message_substring: str | None,
) -> None:
    response = client.get("/admin/api/v1/tap/sync", params=params)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["message"]
    if message_substring is not None:
        assert message_substring in body["message"]


def test_tap_sync_read_only_restored_for_writes(pg_storage: PostgresTestStorage) -> None:
    pg = pg_storage.get_storage()
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        pg.query(
            "INSERT INTO common.bib (year, author, title) VALUES (2000, ARRAY['x'], 'y')",
            read_only=True,
        )
    pg.exec("INSERT INTO common.bib (year, author, title) VALUES (2000, ARRAY['x'], 'y')")
