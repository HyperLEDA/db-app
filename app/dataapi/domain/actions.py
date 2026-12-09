from typing import final

from app.catalogs import layer2
from app.dataapi import repository
from app.dataapi.domain import distance, parameterized_query, reddening
from app.dataapi.presentation import interface
from app.lib.tap import types as tap_types
from app.lib.web import errors
from app.specs import dataapi as spec
from app.specs import fieldapi

ENABLED_CATALOGS = [
    layer2.Catalog.OBJECTS,
    layer2.Catalog.REDSHIFT,
    layer2.Catalog.CORRECTED_CZ,
    layer2.Catalog.MORPHOLOGY,
    layer2.Catalog.GEOMETRY,
]


def _json_cell(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


@final
class Actions(interface.Actions):
    def __init__(
        self,
        repo: repository.Repository,
        fieldapi_client: fieldapi.FieldAPIClient,
    ) -> None:
        self.repo = repo
        self.reddening = reddening.Reddening(repo, fieldapi_client)
        self.distance = distance.Distance(fieldapi_client)
        self.parameterized_query_manager = parameterized_query.ParameterizedQueryManager(repo, ENABLED_CATALOGS)

    def query_simple(self, query: spec.QuerySimpleRequest) -> spec.QuerySimpleResponse:
        return self.parameterized_query_manager.query_simple(query)

    def tap_sync(self, request: spec.TAPSyncRequest) -> spec.TAPSyncResponse:
        result = self.repo.query_with_metadata(request.query, request.maxrec)
        columns: list[spec.TAPVOTableColumn] = []
        for col in result.columns:
            datatype = tap_types.python_to_tap_datatype(col.sample_value)
            columns.append(
                spec.TAPVOTableColumn(
                    name=col.column_name,
                    datatype=datatype,
                    arraysize="*" if datatype == "char" else None,
                )
            )
        data = [[_json_cell(cell) for cell in row] for row in result.rows]
        return spec.TAPSyncResponse(
            resource=spec.TAPVOTableResource(
                table=spec.TAPVOTableTable(columns=columns, data=data),
            )
        )

    def calculate_reddening(self, request: spec.CalculateReddeningRequest) -> spec.CalculateReddeningResponse:
        queries = [
            reddening.ReddeningQuery(photsys=request.photsys, coordinate=coordinate)
            for coordinate in request.coordinates
        ]
        results = self.reddening.calculate(queries)
        if not results[0].filters:
            raise errors.NotFoundError("Photometric system", request.photsys)
        return spec.CalculateReddeningResponse(photsys=request.photsys, results=results)

    def list_reddening_references(self) -> spec.ListReddeningReferencesResponse:
        return self.reddening.list_references()

    def calculate_distance(self, request: spec.CalculateDistanceRequest) -> spec.CalculateDistanceResponse:
        return spec.CalculateDistanceResponse(results=self.distance.calculate(request.targets))
