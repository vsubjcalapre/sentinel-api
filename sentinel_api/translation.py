from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

_CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_COLUMN_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class UnexpectedDatabaseEnumError(Exception):
    """Raised when the database returns an unrecognized enum value."""


USER_ROLE_DB_TO_API: Mapping[str, str] = MappingProxyType(
    {
        "contributor": "contributor",
        "reviewer": "reviewer",
        "admin": "administrator",
    }
)
USER_ROLE_API_TO_DB: Mapping[str, str] = MappingProxyType(
    {api: db for db, api in USER_ROLE_DB_TO_API.items()}
)

OBSERVATION_STATUS_DB_TO_API: Mapping[str, str] = MappingProxyType(
    {
        "submitted": "pending",
        "under_review": "claimed",
        "needs_changes": "needs_changes",
        "approved": "approved",
        "rejected": "rejected",
        "withdrawn": "withdrawn",
    }
)
OBSERVATION_STATUS_API_TO_DB: Mapping[str, str] = MappingProxyType(
    {api: db for db, api in OBSERVATION_STATUS_DB_TO_API.items()}
)

WILDLIFE_CATEGORIES: frozenset[str] = frozenset(
    {"bird", "mammal", "reptile", "amphibian", "insect", "other"}
)
WILDLIFE_CATEGORY_MAP: Mapping[str, str] = MappingProxyType(
    {value: value for value in WILDLIFE_CATEGORIES}
)

_ENUMS_DB_TO_API: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "user_role": USER_ROLE_DB_TO_API,
        "observation_status": OBSERVATION_STATUS_DB_TO_API,
        "wildlife_category": WILDLIFE_CATEGORY_MAP,
    }
)
_ENUMS_API_TO_DB: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "user_role": USER_ROLE_API_TO_DB,
        "observation_status": OBSERVATION_STATUS_API_TO_DB,
        "wildlife_category": WILDLIFE_CATEGORY_MAP,
    }
)

_TABLE_ENUM_COLUMNS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "profile": MappingProxyType({"role": "user_role"}),
        "taxon": MappingProxyType({"category": "wildlife_category"}),
        "observation": MappingProxyType(
            {
                "status": "observation_status",
                "wildlife_category": "wildlife_category",
            }
        ),
        "review_event": MappingProxyType(
            {
                "previous_status": "observation_status",
                "new_status": "observation_status",
            }
        ),
    }
)


def snake_to_camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(part.capitalize() for part in parts[1:])


def camel_to_snake(name: str) -> str:
    return _CAMEL_BOUNDARY.sub(r"\1_\2", name).lower()


def column_to_db(column: str) -> str:
    db_column = camel_to_snake(column)
    if _COLUMN_NAME.fullmatch(db_column) is None:
        raise ValueError("invalid column name")
    return db_column


def translate_enum_to_api(enum_name: str, value: object) -> object:
    if value is None:
        return None
    mapping = _ENUMS_DB_TO_API[enum_name]
    if not isinstance(value, str) or value not in mapping:
        raise UnexpectedDatabaseEnumError(f"unexpected database {enum_name} value")
    return mapping[value]


def translate_enum_to_db(enum_name: str, value: object) -> object:
    if value is None:
        return None
    mapping = _ENUMS_API_TO_DB[enum_name]
    if not isinstance(value, str) or value not in mapping:
        raise ValueError(f"invalid {enum_name} value")
    return mapping[value]


def row_to_api(table: str, row: Mapping[str, object]) -> dict[str, object]:
    enum_columns = _TABLE_ENUM_COLUMNS.get(table, {})
    translated: dict[str, object] = {}
    for key, value in row.items():
        enum_name = enum_columns.get(key)
        if enum_name is not None:
            value = translate_enum_to_api(enum_name, value)
        translated[snake_to_camel(key)] = value
    return translated


def row_to_db(table: str, row: Mapping[str, object]) -> dict[str, object]:
    enum_columns = _TABLE_ENUM_COLUMNS.get(table, {})
    translated: dict[str, object] = {}
    for key, value in row.items():
        db_key = column_to_db(key)
        enum_name = enum_columns.get(db_key)
        if enum_name is not None:
            value = translate_enum_to_db(enum_name, value)
        translated[db_key] = value
    return translated


def filter_value_to_db(table: str, column: str, value: object) -> object:
    db_column = column_to_db(column)
    enum_name = _TABLE_ENUM_COLUMNS.get(table, {}).get(db_column)
    if enum_name is None or value is None:
        return value
    if isinstance(value, (list, tuple, set, frozenset)):
        return [translate_enum_to_db(enum_name, item) for item in value]
    return translate_enum_to_db(enum_name, value)


def report_count_row_to_api(row: Mapping[str, object]) -> dict[str, object]:
    dimension = row.get("dimension")
    bucket = row.get("bucket")
    if dimension == "status":
        bucket = translate_enum_to_api("observation_status", bucket)
    elif dimension == "category":
        bucket = translate_enum_to_api("wildlife_category", bucket)
    return {
        "dimension": dimension,
        "bucket": bucket,
        "observationCount": row.get("observation_count"),
    }
