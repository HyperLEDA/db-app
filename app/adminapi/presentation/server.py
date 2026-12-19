import http
from typing import Annotated

import fastapi
import structlog

from app.adminapi.presentation import interface
from app.lib import audit
from app.lib.web import server
from app.specs import adminapi as spec


class API:
    def __init__(self, actions: interface.Actions) -> None:
        self.actions = actions

    def add_data(
        self,
        request: spec.AddDataRequest,
    ) -> server.APIOkResponse[spec.AddDataResponse]:
        response = self.actions.add_data(request)
        return server.APIOkResponse(data=response)

    def create_source(
        self,
        request: spec.CreateSourceRequest,
    ) -> server.APIOkResponse[spec.CreateSourceResponse]:
        response = self.actions.create_source(request)
        return server.APIOkResponse(data=response)

    def create_table(
        self,
        request: spec.CreateTableRequest,
    ) -> server.APIOkResponse[spec.CreateTableResponse]:
        response, _ = self.actions.create_table(request)
        return server.APIOkResponse(data=response)

    def get_table(
        self, request: Annotated[spec.GetTableRequest, fastapi.Query()]
    ) -> server.APIOkResponse[spec.GetTableResponse]:
        response = self.actions.get_table(request)
        return server.APIOkResponse(data=response)

    def get_table_list(
        self, request: Annotated[spec.GetTableListRequest, fastapi.Query()]
    ) -> server.APIOkResponse[spec.GetTableListResponse]:
        response = self.actions.get_table_list(request)
        return server.APIOkResponse(data=response)

    def get_catalogs(self) -> server.APIOkResponse[spec.GetCatalogsResponse]:
        response = self.actions.get_catalogs()
        return server.APIOkResponse(data=response)

    def get_records(
        self, request: Annotated[spec.GetRecordsRequest, fastapi.Query()]
    ) -> server.APIOkResponse[spec.GetRecordsResponse]:
        response = self.actions.get_records(request)
        return server.APIOkResponse(data=response)

    def patch_table(
        self,
        request: spec.PatchTableRequest,
    ) -> server.APIOkResponse[spec.PatchTableResponse]:
        response = self.actions.patch_table(request)
        return server.APIOkResponse(data=response)

    def save_structured_data(
        self,
        request: spec.SaveStructuredDataRequest,
    ) -> server.APIOkResponse[spec.SaveStructuredDataResponse]:
        response = self.actions.save_structured_data(request)
        return server.APIOkResponse(data=response)

    def start_structured_upload(
        self,
        request: spec.StartStructuredUploadRequest,
    ) -> server.APIOkResponse[spec.StartStructuredUploadResponse]:
        response = self.actions.start_structured_upload(request)
        return server.APIOkResponse(data=response)

    def preview_structured_upload(
        self,
        request: spec.PreviewStructuredUploadRequest,
    ) -> server.APIOkResponse[spec.PreviewStructuredUploadResponse]:
        response = self.actions.preview_structured_upload(request)
        return server.APIOkResponse(data=response)

    def start_crossmatch(
        self,
        request: spec.StartCrossmatchRequest,
    ) -> server.APIOkResponse[spec.StartCrossmatchResponse]:
        response = self.actions.start_crossmatch(request)
        return server.APIOkResponse(data=response)

    def preview_crossmatch(
        self,
        request: spec.PreviewCrossmatchRequest,
    ) -> server.APIOkResponse[spec.PreviewCrossmatchResponse]:
        response = self.actions.preview_crossmatch(request)
        return server.APIOkResponse(data=response)

    def start_select_crossmatch(
        self,
        request: spec.StartSelectCrossmatchRequest,
    ) -> server.APIOkResponse[spec.StartSelectCrossmatchResponse]:
        response = self.actions.start_select_crossmatch(request)
        return server.APIOkResponse(data=response)

    def preview_select_crossmatch(
        self,
        request: spec.PreviewSelectCrossmatchRequest,
    ) -> server.APIOkResponse[spec.PreviewSelectCrossmatchResponse]:
        response = self.actions.preview_select_crossmatch(request)
        return server.APIOkResponse(data=response)

    def start_submit_crossmatch(
        self,
        request: spec.StartSubmitCrossmatchRequest,
    ) -> server.APIOkResponse[spec.StartSubmitCrossmatchResponse]:
        response = self.actions.start_submit_crossmatch(request)
        return server.APIOkResponse(data=response)

    def preview_submit_crossmatch(
        self,
        request: spec.PreviewSubmitCrossmatchRequest,
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchResponse]:
        response = self.actions.preview_submit_crossmatch(request)
        return server.APIOkResponse(data=response)

    def start_submit_crossmatch_v2(
        self,
        request: spec.StartSubmitCrossmatchV2Request,
    ) -> server.APIOkResponse[spec.StartSubmitCrossmatchV2Response]:
        response = self.actions.start_submit_crossmatch_v2(request)
        return server.APIOkResponse(data=response)

    def preview_submit_crossmatch_v2(
        self,
        request: spec.PreviewSubmitCrossmatchV2Request,
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchV2Response]:
        response = self.actions.preview_submit_crossmatch_v2(request)
        return server.APIOkResponse(data=response)

    def start_submit_crossmatch_manual(
        self,
        request: spec.StartSubmitCrossmatchManualRequest,
    ) -> server.APIOkResponse[spec.StartSubmitCrossmatchManualResponse]:
        response = self.actions.start_submit_crossmatch_manual(request)
        return server.APIOkResponse(data=response)

    def preview_submit_crossmatch_manual(
        self,
        request: spec.PreviewSubmitCrossmatchManualRequest,
    ) -> server.APIOkResponse[spec.PreviewSubmitCrossmatchManualResponse]:
        response = self.actions.preview_submit_crossmatch_manual(request)
        return server.APIOkResponse(data=response)

    def set_crossmatch_results(
        self,
        request: spec.SetCrossmatchResultsRequest,
    ) -> server.APIOkResponse[spec.SetCrossmatchResultsResponse]:
        response = self.actions.set_crossmatch_results(request)
        return server.APIOkResponse(data=response)

    def assign_record_pgcs(
        self,
        request: spec.AssignRecordPgcsRequest,
    ) -> server.APIOkResponse[spec.AssignRecordPgcsResponse]:
        response = self.actions.assign_record_pgcs(request)
        return server.APIOkResponse(data=response)

    def merge_pgcs(
        self,
        request: spec.MergePgcsRequest,
    ) -> server.APIOkResponse[spec.MergePgcsResponse]:
        response = self.actions.merge_pgcs(request)
        return server.APIOkResponse(data=response)

    def tap_sync(
        self,
        request: fastapi.Request,
        tap_request: Annotated[spec.TAPSyncRequest, fastapi.Query()],
    ) -> server.APIOkResponse[spec.TAPSyncResponse]:
        _ = request
        response = self.actions.tap_sync(tap_request)
        return server.APIOkResponse(data=response)

    def list_references(self) -> server.APIOkResponse[spec.ListReferencesResponse]:
        response = self.actions.list_references()
        return server.APIOkResponse(data=response)

    def list_reference_rows(
        self,
        schema: str,
        table: str,
        request: Annotated[spec.ListReferenceRowsRequest, fastapi.Query()],
    ) -> server.APIOkResponse[spec.ListReferenceRowsResponse]:
        response = self.actions.list_reference_rows(schema, table, request)
        return server.APIOkResponse(data=response)

    def list_reference_field_options(
        self,
        schema: str,
        table: str,
        field: str,
        request: Annotated[spec.ListReferenceFieldOptionsRequest, fastapi.Query()],
    ) -> server.APIOkResponse[spec.ListReferenceFieldOptionsResponse]:
        response = self.actions.list_reference_field_options(schema, table, field, request)
        return server.APIOkResponse(data=response)

    def create_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.CreateReferenceRowRequest,
    ) -> server.APIOkResponse[spec.CreateReferenceRowResponse]:
        response = self.actions.create_reference_row(schema, table, request)
        return server.APIOkResponse(data=response)

    def patch_reference_row(
        self,
        schema: str,
        table: str,
        request: spec.PatchReferenceRowRequest,
    ) -> server.APIOkResponse[spec.PatchReferenceRowResponse]:
        response = self.actions.patch_reference_row(schema, table, request)
        return server.APIOkResponse(data=response)


class Server(server.WebServer):
    def __init__(
        self,
        actions: interface.Actions,
        config: server.ServerConfig,
        logger: structlog.stdlib.BoundLogger,
        action_recorder: audit.ActionRecorder,
        auth_enabled: bool = True,
    ) -> None:
        api = API(actions)

        routes: list[server.Route] = [
            server.Route(
                "/v1/table/data",
                http.HTTPMethod.POST,
                api.add_data,
                "Add new data to the table",
                """Inserts new data to the table.
Deduplicates rows based on their contents.
If two rows were identical this method will only insert the last one.""",
                requires_auth=True,
                audit_action=True,
                log_request_body=False,
                tags=["write"],
            ),
            server.Route(
                "/v1/source",
                http.HTTPMethod.POST,
                api.create_source,
                "New internal source entry",
                "Creates new source entry in the database for internal communication and unpublished articles.",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/table",
                http.HTTPMethod.POST,
                api.create_table,
                "Get or create schema for the table.",
                """Creates new schema for the table which can later be used to upload data.
**Important**: If the table with the specified name already exists, returns the ID of the
previously created table without altering its schema. The bibliography for the provided
bibcode may still be created or updated.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/table",
                http.HTTPMethod.GET,
                api.get_table,
                "Retrieve table information",
                "Fetches details about a specific table using the provided table name",
                requires_auth=True,
            ),
            server.Route(
                "/v1/tables",
                http.HTTPMethod.GET,
                api.get_table_list,
                "List tables",
                "Returns a paginated list of tables matching the search query by name or description",
                requires_auth=True,
            ),
            server.Route(
                "/v1/catalogs",
                http.HTTPMethod.GET,
                api.get_catalogs,
                "List layer 1 catalog structures",
                "Returns the writable column structure of every layer 1 catalog.",
            ),
            server.Route(
                "/v1/records",
                http.HTTPMethod.GET,
                api.get_records,
                "List records",
                "Returns a paginated list of records for a table with their original data.",
                requires_auth=True,
            ),
            server.Route(
                "/v1/table",
                http.HTTPMethod.PATCH,
                api.patch_table,
                "Patch table schema",
                """Patches the schema of the table.

Only provided fields will be updated; omitted fields will remain unchanged.

**Example 1**: Update column metadata (UCD and unit):
```json
{
    "table_name": "my_table",
    "columns": {
        "ra": {
            "ucd": "pos.eq.ra",
            "unit": "hourangle"
        },
        "dec": {
            "ucd": "pos.eq.dec",
            "unit": "deg"
        }
    }
}
```

**Example 2**: Add a column description:
```json
{
    "table_name": "my_table",
    "columns": {
        "vmag": {
            "description": "Visual magnitude in the V band"
        }
    }
}
```

**Example 3**: Change the table description:
```json
{
    "table_name": "my_table",
    "description": "Photometric catalog from Smith et al."
}
```

**Example 4**: Change the table datatype:
```json
{
    "table_name": "my_table",
    "datatype": "preliminary"
}
```

**Example 5**: Rename the table (updates `layer0.tables` and the physical `rawdata` relation):
```json
{
    "table_name": "my_table",
    "new_table_name": "my_table_v2"
}
```""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/records/crossmatch",
                http.HTTPMethod.POST,
                api.set_crossmatch_results,
                "Set crossmatch results",
                """Bulk write crossmatch results. Each entry contains only the fields needed for that status (no nulls).
At least one status block must be present.

**Example 1 – minimal (all new objects):**
```json
{
  "statuses": {
    "new": { "record_ids": ["uuid-1", "uuid-2"] }
  }
}
```

**Example 2 – mixed statuses:**
```json
{
  "statuses": {
    "new": { "record_ids": ["uuid-1", "uuid-2"] },
    "existing": { "record_ids": ["uuid-3"], "pgcs": [42] },
    "collided": {
      "record_ids": ["uuid-4"],
      "possible_matches": [[40, 41, 42]],
      "triage_statuses": ["resolved"]
    }
  }
}
```""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/records/pgcs",
                http.HTTPMethod.POST,
                api.assign_record_pgcs,
                "Assign PGCs to records",
                """Assigns PGC numbers to records. Provide exactly one of:

- `record_ids`: finalize from crossmatch metadata. Each record must already have
  `POST /v1/records/crossmatch` results with at most one candidate. Only fills null
  `records.pgc`. Multi-candidate rows are rejected. All-or-nothing.
- `assignments`: explicit `{record_id, pgc}` mappings. Overwrites existing assignments.
  Non-null target PGCs must already exist. Null `pgc` values mint one shared new PGC
  for all such records in the request. No crossmatch precondition.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/pgc/merge",
                http.HTTPMethod.POST,
                api.merge_pgcs,
                "Merge PGC objects",
                """Reassigns layer0 records for one or more merges in a single request.
Each merge maps source PGCs onto one target PGC. Source PGC identifiers themselves are not removed.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/data/structured",
                http.HTTPMethod.POST,
                api.save_structured_data,
                "Write structured data to layer 1",
                """Bulk write columnar data into a layer 1 catalog table. Records are identified by
internal LEDA IDs (must already be registered there). Use `catalog` to target `icrs`,
`designation`, or `redshift`. Column names and units are given once; `data` is a 2D array of rows.
For every column that has unit metadata in the database, the request must include that column in
`units`.

**Example 1 – designation (no units):**
```json
{
  "catalog": "designation",
  "columns": ["design"],
  "units": {},
  "ids": ["uuid-1", "uuid-2"],
  "data": [["NGC 1234"], ["NGC 5678"]]
}
```

**Example 2 – ICRS (with units, values in degrees):**
```json
{
  "catalog": "icrs",
  "columns": ["ra", "dec", "e_ra", "e_dec"],
  "units": {"ra": "deg", "dec": "deg", "e_ra": "deg", "e_dec": "deg"},
  "ids": ["uuid-1"],
  "data": [[100.0, 20.0, 0.5, 0.5]]
}
```
""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/data/structured/upload",
                http.HTTPMethod.POST,
                api.start_structured_upload,
                "Start structured catalog upload",
                """Start a task to upload data from a layer 0 table into a layer 1 catalog.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/tasks/crossmatch",
                http.HTTPMethod.POST,
                api.start_crossmatch,
                "Start crossmatch",
                """Start a task to cross-identify records in a layer 0 table against layer 2 objects.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/tasks/crossmatch/preview",
                http.HTTPMethod.POST,
                api.preview_crossmatch,
                "Preview crossmatch",
                (
                    "Cross-identify a random sample of records in a layer 0 table against layer 2 objects "
                    "without writing anything."
                ),
                requires_auth=True,
            ),
            server.Route(
                "/v1/tasks/select-crossmatch",
                http.HTTPMethod.POST,
                api.start_select_crossmatch,
                "Start select crossmatch",
                """Start a task that collects candidate PGCs for records in a layer 0 table.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/tasks/select-crossmatch/preview",
                http.HTTPMethod.POST,
                api.preview_select_crossmatch,
                "Preview select crossmatch",
                ("Collect candidate PGCs for a random sample of records in a layer 0 table without writing anything."),
                requires_auth=True,
            ),
            server.Route(
                "/v1/tasks/submit-crossmatch",
                http.HTTPMethod.POST,
                api.start_submit_crossmatch,
                "Start submit crossmatch",
                """Start a task that assigns PGCs from crossmatch results with at most one candidate.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/tasks/submit-crossmatch/preview",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch,
                "Preview submit crossmatch",
                (
                    "Count crossmatch records with at most one candidate that would be assigned a PGC, "
                    "and return a sample, without writing anything."
                ),
                requires_auth=True,
            ),
            server.Route(
                "/v2/tasks/submit-crossmatch",
                http.HTTPMethod.POST,
                api.start_submit_crossmatch_v2,
                "Start submit crossmatch v2",
                """Start a task that assigns PGCs from crossmatch candidates using a rules engine.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v2/tasks/submit-crossmatch/preview",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch_v2,
                "Preview submit crossmatch v2",
                (
                    "Evaluate submit-crossmatch v2 rules on a sample of eligible records "
                    "and return outcomes without writing anything."
                ),
                requires_auth=True,
            ),
            server.Route(
                "/v1/tasks/submit-crossmatch-manual",
                http.HTTPMethod.POST,
                api.start_submit_crossmatch_manual,
                "Start submit crossmatch manual",
                """Start a task that assigns PGCs from a single manual crossmatch choice per record.""",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/tasks/submit-crossmatch-manual/preview",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch_manual,
                "Preview submit crossmatch manual",
                (
                    "Sample records with a single manual crossmatch choice and return the PGC "
                    "that would be assigned, without writing anything."
                ),
                requires_auth=True,
            ),
            server.Route(
                "/v1/data/structured/preview",
                http.HTTPMethod.POST,
                api.preview_structured_upload,
                "Preview structured catalog upload",
                """Evaluate catalog field expressions on a sample of rows of a layer 0 table without writing anything.
Syntax errors and missing columns are reported per field in `errors`; other fields are still evaluated.""",
                requires_auth=True,
            ),
            server.Route(
                "/v1/tap/sync",
                http.HTTPMethod.GET,
                api.tap_sync,
                "Execute an arbitrary SQL query (TAP /sync).",
                "Runs a read-only SQL query and returns a VOTable-like JSON payload.",
                requires_auth=True,
                rate_limit="60/minute",
            ),
            server.Route(
                "/v1/references",
                http.HTTPMethod.GET,
                api.list_references,
                "List editable reference tables",
                "Returns metadata for tables marked with type reference, used to render admin forms.",
                requires_auth=True,
            ),
            server.Route(
                "/v1/references/{schema}/{table}/rows",
                http.HTTPMethod.GET,
                api.list_reference_rows,
                "List reference table rows",
                "Returns paginated rows from a table marked with type reference.",
                requires_auth=True,
            ),
            server.Route(
                "/v1/references/{schema}/{table}/rows",
                http.HTTPMethod.POST,
                api.create_reference_row,
                "Create a reference table row",
                "Creates a row in a table marked with type reference.",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/references/{schema}/{table}/rows",
                http.HTTPMethod.PATCH,
                api.patch_reference_row,
                "Update a reference table row",
                "Partially updates a row in a table marked with type reference.",
                requires_auth=True,
                audit_action=True,
                tags=["write"],
            ),
            server.Route(
                "/v1/references/{schema}/{table}/fields/{field}/options",
                http.HTTPMethod.GET,
                api.list_reference_field_options,
                "List reference field options",
                "Returns paginated options for a foreign-key reference field.",
                requires_auth=True,
            ),
        ]

        super().__init__(
            routes,
            config,
            logger,
            auth_enabled=auth_enabled,
            action_recorder=action_recorder,
        )
