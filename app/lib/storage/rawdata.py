RAWDATA_SCHEMA = "rawdata"
INTERNAL_COLUMN_PREFIX = "__"
INTERNAL_ID_COLUMN_NAME = "__record_id"
ROW_HASH_COLUMN_NAME = "__row_hash"


def is_internal_column(name: str) -> bool:
    return name.startswith(INTERNAL_COLUMN_PREFIX)
