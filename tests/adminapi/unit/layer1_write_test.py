from unittest import mock

import pytest

from app.adminapi.domain.layer1_write import Layer1Writer
from app.catalogs.layer1 import DesignationCatalogObject, ICRSCatalogObject
from app.lib.web.errors import NotFoundError
from app.specs import adminapi


def test_designation_save_passes_design_through() -> None:
    repo = mock.Mock()
    repo.get_column_units.return_value = {}
    writer = Layer1Writer(repo, mock.Mock())

    request = adminapi.SaveStructuredDataRequest(
        catalog="designation",
        columns=["design"],
        ids=["r1"],
        data=[["ngc905"]],
    )
    writer.save_data(request)

    repo.save_structured_data.assert_called_once_with(
        DesignationCatalogObject.layer1_table(),
        ["design"],
        ["r1"],
        [["ngc905"]],
        conflict_keys=DesignationCatalogObject.layer1_primary_keys(),
    )


def test_non_designation_save_is_unaffected() -> None:
    repo = mock.Mock()
    repo.get_column_units.return_value = {"ra": "deg", "dec": "deg"}
    writer = Layer1Writer(repo, mock.Mock())

    request = adminapi.SaveStructuredDataRequest(
        catalog="icrs",
        columns=["ra", "dec"],
        units={"ra": "deg", "dec": "deg"},
        ids=["r1"],
        data=[[12.1, 0.1]],
    )
    writer.save_data(request)

    repo.save_structured_data.assert_called_once_with(
        ICRSCatalogObject.layer1_table(),
        ["ra", "dec"],
        ["r1"],
        [[12.1, 0.1]],
        conflict_keys=ICRSCatalogObject.layer1_primary_keys(),
    )


def test_start_upload_unknown_catalog() -> None:
    writer = Layer1Writer(mock.Mock(), mock.Mock())
    with pytest.raises(NotFoundError):
        writer.start_upload(
            adminapi.StartStructuredUploadRequest(catalog="missing", params={"table_name": "raw", "ra": 'col("ra")'})
        )
