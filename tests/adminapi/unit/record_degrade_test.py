import uuid
from unittest import mock

from app.adminapi.repository.layer0.tables import Layer0TableRepository
from app.adminapi.repository.layer1 import Layer1Repository


def test_fetch_records_keeps_rows_when_raw_table_query_fails() -> None:
    storage = mock.MagicMock()
    storage.query.side_effect = [
        [
            {"id": 1, "pgc": None, "table_name": "gone"},
            {"id": 2, "pgc": None, "table_name": "kept"},
        ],
        [],
        RuntimeError("missing relation"),
        [{"__record_id": 2, "__row_hash": uuid.UUID(int=2), "name": "ok"}],
    ]
    records = Layer0TableRepository(storage).fetch_records(None, limit=25, row_offset=0)
    assert [record.id for record in records] == [1, 2]
    assert records[0].original_data == {}
    assert records[1].original_data == {"name": "ok"}


def test_fetch_records_reads_candidates_from_table_and_metadata() -> None:
    storage = mock.MagicMock()
    storage.query.side_effect = [
        [
            {
                "id": 10,
                "pgc": None,
                "table_name": "t",
                "triage_status": None,
                "crossmatch_metadata": None,
            },
            {
                "id": 20,
                "pgc": None,
                "table_name": "t",
                "triage_status": "pending",
                "crossmatch_metadata": {"candidates": [{"pgc": 2}]},
            },
            {
                "id": 30,
                "pgc": None,
                "table_name": "t",
                "triage_status": "pending",
                "crossmatch_metadata": {"candidates": [{"pgc": 4}, {"pgc": 3}]},
            },
            {
                "id": 40,
                "pgc": None,
                "table_name": "t",
                "triage_status": None,
                "crossmatch_metadata": None,
            },
        ],
        [
            {"record_id": 10, "pgc": 1},
            {"record_id": 30, "pgc": 3},
            {"record_id": 30, "pgc": 5},
            {"record_id": 40, "pgc": None},
        ],
        [],
    ]
    records = Layer0TableRepository(storage).fetch_records(None, limit=25, row_offset=0)
    by_id = {record.id: record.crossmatch_candidates for record in records}
    assert by_id[10] == [1]
    assert by_id[20] == [2]
    assert by_id[30] == [3, 5, 4]
    assert by_id[40] == []


def test_layer1_getters_skip_null_required_fields() -> None:
    storage = mock.MagicMock()
    repo = Layer1Repository(storage, mock.MagicMock())

    storage.query.return_value = [
        {"record_id": 1, "ra": None, "e_ra": 1, "dec": 2, "e_dec": 3},
        {"record_id": 2, "ra": 1.0, "e_ra": 0.1, "dec": 2.0, "e_dec": 0.2},
    ]
    icrs = repo.get_icrs_records([1, 2])
    assert icrs[0] is None and icrs[1] is not None and icrs[1].ra == 1.0

    storage.query.return_value = [
        {"record_id": 1, "cz": None, "e_cz": 1},
        {"record_id": 2, "cz": 100.0, "e_cz": None},
    ]
    with mock.patch.object(repo, "get_column_units", return_value={"e_cz": "km/s"}):
        redshift = repo.get_redshift_records([1, 2])
    assert redshift[0] is None and redshift[1] is not None
    assert redshift[1].cz == 100.0 and redshift[1].e_cz == 100.0


def test_fetch_records_applies_cursor_filters() -> None:
    storage = mock.MagicMock()
    storage.query.return_value = []

    Layer0TableRepository(storage).fetch_records(
        "sdss",
        limit=1,
        row_offset=0,
        triage_status="pending",
        after_id=10,
    )
    table_query, table_params = storage.query.call_args.args[0], storage.query.call_args.kwargs["params"]
    assert "o.id > %s" in table_query.as_string(None)
    assert "ORDER BY o.id asc" in table_query.as_string(None)
    assert table_params == [10, "pending", 1, 0, "sdss"]

    storage.query.reset_mock()
    Layer0TableRepository(storage).fetch_records(
        None,
        limit=1,
        row_offset=0,
        order_direction="desc",
        before_id=10,
    )
    all_query, all_params = storage.query.call_args.args[0], storage.query.call_args.kwargs["params"]
    assert "o.id < %s" in all_query.as_string(None)
    assert "ORDER BY o.id desc" in all_query.as_string(None)
    assert all_params == [10, 1, 0]
