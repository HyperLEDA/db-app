from unittest import mock

import pytest

from app.catalogs import layer2
from app.dataapi.domain import parameterized_query
from app.lib.web import errors
from app.specs import dataapi

DEFAULT = [
    layer2.Catalog.OBJECTS,
    layer2.Catalog.REDSHIFT,
]


def test_none_returns_default() -> None:
    assert parameterized_query.resolve_query_catalogs(None, DEFAULT) == DEFAULT


def test_subset_preserves_request_order() -> None:
    assert parameterized_query.resolve_query_catalogs(
        ["redshift", "objects"],
        DEFAULT,
    ) == [layer2.Catalog.REDSHIFT, layer2.Catalog.OBJECTS]


def test_deduplicates() -> None:
    assert parameterized_query.resolve_query_catalogs(
        ["objects", "objects"],
        DEFAULT,
    ) == [layer2.Catalog.OBJECTS]


def test_empty_list_raises() -> None:
    with pytest.raises(errors.RuleValidationError, match="must not be empty"):
        parameterized_query.resolve_query_catalogs([], DEFAULT)


def test_unknown_catalog_raises() -> None:
    with pytest.raises(errors.RuleValidationError, match="Unknown catalog"):
        parameterized_query.resolve_query_catalogs(["not_a_catalog"], DEFAULT)


def test_unavailable_catalog_raises() -> None:
    with pytest.raises(errors.RuleValidationError, match="not available"):
        parameterized_query.resolve_query_catalogs(
            ["note"],
            DEFAULT,
        )


@pytest.fixture
def manager() -> tuple[mock.Mock, parameterized_query.ParameterizedQueryManager]:
    repo = mock.Mock()
    repo.query_catalogs.return_value = []
    repo.find_pgcs_by_designation.return_value = []
    repo.find_pgcs_by_equatorial.return_value = []
    repo.find_pgcs_unfiltered.return_value = []
    return repo, parameterized_query.ParameterizedQueryManager(
        repo=repo,
        enabled_catalogs=DEFAULT,
    )


def test_name_search_calls_designation_finder(
    manager: tuple[mock.Mock, parameterized_query.ParameterizedQueryManager],
) -> None:
    repo, manager_instance = manager
    query = dataapi.QuerySimpleRequest(name="NGC", page=2, page_size=25)
    with mock.patch("app.dataapi.responders.StructuredResponder") as responder_cls:
        responder = mock.MagicMock()
        responder_cls.return_value = responder
        responder.build_response.return_value = mock.Mock()
        manager_instance.query_simple(query)

    repo.find_pgcs_by_designation.assert_called_once_with("NGC", 25, 50)


def test_pgc_filter_paginates_in_memory(
    manager: tuple[mock.Mock, parameterized_query.ParameterizedQueryManager],
) -> None:
    repo, manager_instance = manager
    query = dataapi.QuerySimpleRequest(pgcs=[3, 1, 2], page=1, page_size=1)
    with mock.patch("app.dataapi.responders.StructuredResponder") as responder_cls:
        responder = mock.MagicMock()
        responder_cls.return_value = responder
        responder.build_response.return_value = mock.Mock()
        manager_instance.query_simple(query)

    repo.find_pgcs_by_designation.assert_not_called()
    repo.find_pgcs_by_equatorial.assert_not_called()
    repo.query_catalogs.assert_called_once()
    assert repo.query_catalogs.call_args.args[1] == [2]


def test_unfiltered_search_calls_unfiltered_finder(
    manager: tuple[mock.Mock, parameterized_query.ParameterizedQueryManager],
) -> None:
    repo, manager_instance = manager
    query = dataapi.QuerySimpleRequest(page=1, page_size=10)
    with mock.patch("app.dataapi.responders.StructuredResponder") as responder_cls:
        responder = mock.MagicMock()
        responder_cls.return_value = responder
        responder.build_response.return_value = mock.Mock()
        manager_instance.query_simple(query)

    repo.find_pgcs_unfiltered.assert_called_once_with(10, 10)


def test_always_builds_response(
    manager: tuple[mock.Mock, parameterized_query.ParameterizedQueryManager],
) -> None:
    _, manager_instance = manager
    query = dataapi.QuerySimpleRequest(name="NGC")
    with mock.patch("app.dataapi.responders.StructuredResponder") as responder_cls:
        responder = mock.MagicMock()
        responder_cls.return_value = responder
        responder.build_response.return_value = mock.Mock()
        manager_instance.query_simple(query)

    responder.build_response.assert_called_once()
    responder.build_response_from_catalog.assert_not_called()
