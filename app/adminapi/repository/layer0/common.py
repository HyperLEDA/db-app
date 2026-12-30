from typing import Any

import structlog

from app.catalogs.layer0 import INTERNAL_COLUMN_PREFIX as INTERNAL_COLUMN_PREFIX
from app.catalogs.layer0 import INTERNAL_ID_COLUMN_NAME as INTERNAL_ID_COLUMN_NAME
from app.catalogs.layer0 import RAWDATA_SCHEMA as RAWDATA_SCHEMA
from app.catalogs.layer0 import ROW_HASH_COLUMN_NAME as ROW_HASH_COLUMN_NAME
from app.catalogs.layer0 import is_internal_column as is_internal_column
from app.catalogs.layer0 import rawdata_table as rawdata_table

log: structlog.stdlib.BoundLogger = structlog.get_logger()


def metadata_to_candidates(metadata: dict[str, Any] | None) -> list[int]:
    if not isinstance(metadata, dict):
        return []
    raw_candidates = metadata.get("candidates")
    if isinstance(raw_candidates, list):
        pgcs: list[Any] = []
        for item in raw_candidates:
            if isinstance(item, dict) and item.get("pgc") is not None:
                pgcs.append(item["pgc"])
            elif isinstance(item, int):
                pgcs.append(item)
        return _candidate_ids(pgcs)
    if "pgc" in metadata and metadata["pgc"] is not None:
        return _candidate_ids([metadata["pgc"]])
    if "possible_matches" in metadata and metadata["possible_matches"] is not None:
        return _candidate_ids(metadata["possible_matches"])
    return []


def _candidate_ids(values: Any) -> list[int]:
    try:
        return [int(value) for value in values]
    except (TypeError, ValueError) as exc:
        log.error("Failed to read crossmatch candidates", exc_info=exc)
        return []
