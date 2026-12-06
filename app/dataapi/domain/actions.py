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

METADATA_ALLOWED_SCHEMAS = frozenset(
    {
        "common",
        "rawdata",
        "designation",
        "icrs",
        "cz",
        "layer2",
        "layer0",
        "nature",
        "note",
        "photometry",
        "distance",
        "morphology",
    },
)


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

    def tap_tables(self, request: spec.ListTAPTablesRequest) -> spec.ListTAPTablesResponse:
        include_columns = request.detail == spec.Detail.MAX
        tables = self.repo.list_tables_with_columns(
            sorted(METADATA_ALLOWED_SCHEMAS),
            include_columns=include_columns,
        )
        schemas: dict[str, list[spec.TAPTableInfo]] = {}
        for table in tables:
            columns: list[spec.TAPColumnInfo] | None = None
            if include_columns:
                columns = [
                    spec.TAPColumnInfo(
                        name=c.name,
                        datatype=tap_types.pg_to_tap_datatype(c.data_type),
                        unit=c.unit,
                        ucd=c.ucd,
                        description=c.description,
                    )
                    for c in sorted(table.columns.values(), key=lambda col: col.name)
                ]
            schemas.setdefault(table.schema, []).append(
                spec.TAPTableInfo(
                    name=f'{table.schema}."{table.name}"',
                    type="table",
                    description=table.description,
                    columns=columns,
                )
            )
        return spec.ListTAPTablesResponse(
            schemas=[
                spec.TAPSchemaEntry(schema_name=schema_name, tables=schema_tables)
                for schema_name, schema_tables in sorted(schemas.items())
            ]
        )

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
