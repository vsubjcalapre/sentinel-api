from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

import httpx
from postgrest.exceptions import APIError
from supabase import Client

from sentinel_api.config import Settings
from sentinel_api.supabase_client import (
    DEFAULT_DB_TIMEOUT_SECONDS,
    get_supabase,
    validate_timeout,
)
from sentinel_api.translation import (
    UnexpectedDatabaseEnumError,
    column_to_db,
    filter_value_to_db,
    report_count_row_to_api,
    row_to_api,
    row_to_db,
)

MAX_PAGE_SIZE = 100
MAX_BATCH_SIZE = 100
_TABLE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")

FilterOperator = Literal[
    "eq", "neq", "in", "is", "is_not", "gt", "gte", "lt", "lte", "ilike"
]
_VALID_OPERATORS: frozenset[str] = frozenset(
    {"eq", "neq", "in", "is", "is_not", "gt", "gte", "lt", "lte", "ilike"}
)


class DatabaseError(Exception):
    """Raised when the Supabase Database API cannot complete a request."""


class ConsentRejectedByDatabaseError(DatabaseError):
    """Raised when the database consent trigger refuses a write.

    The schema's ``require_contributor_consent`` trigger raises SQLSTATE 42501
    when a Contributor has no Consent to the current Privacy Notice. This is a
    client state problem, not an outage: callers must ask for renewed Consent
    instead of retrying.
    """


class OwnershipConflictError(Exception):
    """Raised when an idempotent write targets a row not owned by the caller."""


# SQLSTATE and message raised by `require_contributor_consent()` in
# sentinel-specs/development/migration/v1.0.0.sql. Both must match, so a real
# privilege misconfiguration (also 42501) still surfaces as an outage.
CONSENT_REJECTED_SQLSTATE = "42501"
CONSENT_REJECTED_MESSAGE = "Consent to the current Privacy Notice is required"


def _database_error(error: Exception) -> DatabaseError:
    if (
        isinstance(error, APIError)
        and error.code == CONSENT_REJECTED_SQLSTATE
        and isinstance(error.message, str)
        and error.message.startswith(CONSENT_REJECTED_MESSAGE)
    ):
        return ConsentRejectedByDatabaseError(
            "Contributor Consent was rejected by the database"
        )
    return DatabaseError("Supabase request failed")


@dataclass(frozen=True)
class QueryFilter:
    column: str
    operator: FilterOperator = "eq"
    value: object = None


FiltersInput = Mapping[str, object] | Sequence[QueryFilter]


class SupabaseDatabase:
    def __init__(
        self,
        *,
        client: Client | None = None,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_DB_TIMEOUT_SECONDS,
    ) -> None:
        self._timeout = validate_timeout(timeout)
        self._client = client
        self._settings = settings
        self._transport = transport

    def _get_client(self) -> Client:
        if self._client is not None:
            return self._client
        return get_supabase(
            require_server_key=True,
            settings=self._settings,
            transport=self._transport,
            timeout=self._timeout,
        )

    def list_page(
        self,
        table: str,
        *,
        filters: FiltersInput | None = None,
        columns: Sequence[str] | None = None,
        order_by: str | Sequence[tuple[str, bool]] | None = None,
        descending: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")

        select_expr = self._build_select(columns)
        normalized_filters = self._normalize_filters(table, filters)
        order_clauses = self._normalize_order(order_by, descending=descending)

        try:
            query: Any = self._get_client().table(table).select(select_expr)
            query = self._apply_filters(query, normalized_filters)
            for order_column, is_desc in order_clauses:
                query = query.order(order_column, desc=is_desc)
            result = query.range(offset, offset + limit - 1).execute().data
        except Exception as error:
            raise _database_error(error) from error

        return self._translate_rows(table, result)

    def get_one(
        self,
        table: str,
        *,
        filters: FiltersInput,
        columns: Sequence[str] | None = None,
    ) -> dict[str, object] | None:
        if not filters:
            raise ValueError("filters must not be empty")
        rows = self.list_page(
            table,
            filters=filters,
            columns=columns,
            offset=0,
            limit=1,
        )
        return rows[0] if rows else None

    def get_by_uuid(
        self,
        table: str,
        row_uuid: str,
        *,
        columns: Sequence[str] | None = None,
    ) -> dict[str, object] | None:
        self._validate_non_empty_id(row_uuid, "row_uuid")
        return self.get_one(table, filters={"uuid": row_uuid}, columns=columns)

    def insert(
        self,
        table: str,
        row: Mapping[str, object],
    ) -> dict[str, object]:
        self._validate_table(table)
        if not row:
            raise ValueError("row must not be empty")
        db_row = row_to_db(table, row)

        try:
            result = self._get_client().table(table).insert(db_row).execute().data
        except Exception as error:
            raise _database_error(error) from error

        rows = self._translate_rows(table, result)
        if len(rows) != 1:
            raise DatabaseError("Supabase returned an invalid response")
        return rows[0]

    def upsert(
        self,
        table: str,
        row: Mapping[str, object],
        *,
        on_conflict: str | Sequence[str],
    ) -> dict[str, object]:
        self._validate_table(table)
        if not row:
            raise ValueError("row must not be empty")
        if isinstance(on_conflict, str):
            conflict_cols = [col.strip() for col in on_conflict.split(",") if col.strip()]
        else:
            conflict_cols = list(on_conflict)
        if not conflict_cols:
            raise ValueError("on_conflict must not be empty")
        db_on_conflict = ",".join(column_to_db(col) for col in conflict_cols)
        db_row = row_to_db(table, row)

        try:
            result = (
                self._get_client()
                .table(table)
                .upsert(
                    db_row,
                    on_conflict=db_on_conflict,
                    ignore_duplicates=False,
                )
                .execute()
                .data
            )
        except Exception as error:
            raise _database_error(error) from error

        rows = self._translate_rows(table, result)
        if len(rows) != 1:
            raise DatabaseError("Supabase returned an invalid response")
        return rows[0]

    def update(
        self,
        table: str,
        values: Mapping[str, object],
        *,
        filters: FiltersInput,
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        if not values:
            raise ValueError("values must not be empty")
        if not filters:
            raise ValueError("filters must not be empty")

        db_values = row_to_db(table, values)
        normalized_filters = self._normalize_filters(table, filters)

        try:
            query: Any = self._get_client().table(table).update(db_values)
            query = self._apply_filters(query, normalized_filters)
            result = query.execute().data
        except Exception as error:
            raise _database_error(error) from error

        return self._translate_rows(table, result)

    def upsert_batch(
        self,
        table: str,
        rows: Sequence[Mapping[str, object]],
        *,
        account_uuid: str,
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        self._validate_non_empty_id(account_uuid, "account_uuid")
        if len(rows) > MAX_BATCH_SIZE:
            raise ValueError(f"batch size must not exceed {MAX_BATCH_SIZE}")
        if not rows:
            return []

        unique_rows: dict[str, dict[str, object]] = {}
        for row in rows:
            db_row = row_to_db(table, row)
            row_uuid = db_row.get("uuid")
            if not isinstance(row_uuid, str) or not row_uuid:
                raise ValueError("every row must have a non-empty uuid")
            if "created_by" in db_row and db_row["created_by"] != account_uuid:
                raise ValueError("createdBy must match account_uuid")
            db_row["created_by"] = account_uuid

            existing = unique_rows.get(row_uuid)
            if existing is not None and existing != db_row:
                raise ValueError("batch contains conflicting rows for the same uuid")
            unique_rows[row_uuid] = db_row

        ordered_uuids = list(unique_rows.keys())
        client = self._get_client()

        try:
            existing_data = (
                client.table(table)
                .select("uuid,created_by")
                .in_("uuid", ordered_uuids)
                .execute()
                .data
            )
        except Exception as error:
            raise _database_error(error) from error

        existing_rows = self._validate_row_list(existing_data)

        for existing_row in existing_rows:
            existing_uuid = existing_row.get("uuid")
            if not isinstance(existing_uuid, str):
                raise DatabaseError("Supabase returned an invalid response")
            if existing_row.get("created_by") != account_uuid:
                raise OwnershipConflictError(
                    "one or more rows are owned by another account"
                )

        try:
            upserted = (
                client.table(table)
                .upsert(
                    [unique_rows[row_uuid] for row_uuid in ordered_uuids],
                    on_conflict="uuid",
                    ignore_duplicates=False,
                )
                .execute()
                .data
            )
        except Exception as error:
            raise _database_error(error) from error

        persisted_by_uuid: dict[str, dict[str, object]] = {}
        for translated in self._translate_rows(table, upserted):
            row_uuid = translated.get("uuid")
            if not isinstance(row_uuid, str):
                raise DatabaseError("Supabase returned an invalid response")
            persisted_by_uuid[row_uuid] = translated

        if len(persisted_by_uuid) != len(ordered_uuids):
            raise DatabaseError("Supabase returned an invalid response")
        return [persisted_by_uuid[row_uuid] for row_uuid in ordered_uuids]

    def current_privacy_notice_uuid(self) -> str | None:
        result = self._rpc("current_privacy_notice_uuid", {})
        if result is None:
            return None
        if not isinstance(result, str) or not result:
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def has_current_consent(self, account_uuid: str) -> bool:
        self._validate_non_empty_id(account_uuid, "account_uuid")
        result = self._rpc("has_current_consent", {"p_account": account_uuid})
        if not isinstance(result, bool):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def report_observation_counts(
        self,
        date_from: date | str,
        date_to: date | str,
    ) -> list[dict[str, object]]:
        p_from = self._format_date(date_from, "date_from")
        p_to = self._format_date(date_to, "date_to")
        result = self._rpc(
            "report_observation_counts",
            {"p_from": p_from, "p_to": p_to},
        )
        rows = self._validate_row_list(result)
        try:
            return [report_count_row_to_api(row) for row in rows]
        except UnexpectedDatabaseEnumError as error:
            raise DatabaseError("Supabase returned an invalid response") from error

    def run_retention_purge(self) -> list[str]:
        result = self._rpc("run_retention_purge", {})
        return self._extract_storage_paths(result)

    def erase_contributor(self, account_uuid: str) -> list[str]:
        self._validate_non_empty_id(account_uuid, "account_uuid")
        result = self._rpc("erase_contributor", {"p_account": account_uuid})
        return self._extract_storage_paths(result)

    def apply_contributor_observation_action(
        self,
        *,
        operation: str,
        actor: str,
        observation_uuid: str,
        payload: Mapping[str, object],
        media_uuids: Sequence[str] | None,
    ) -> dict[str, object]:
        self._validate_non_empty_id(actor, "actor")
        self._validate_non_empty_id(observation_uuid, "observation_uuid")
        result = self._rpc(
            "apply_contributor_observation_action",
            {
                "p_operation": operation,
                "p_actor": actor,
                "p_observation_uuid": observation_uuid,
                "p_payload": dict(payload),
                "p_media_uuids": list(media_uuids) if media_uuids is not None else None,
            },
        )
        if not isinstance(result, dict) or not isinstance(result.get("outcome"), str):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def apply_review_action(
        self,
        *,
        operation: str,
        actor: str,
        observation_uuid: str,
        payload: Mapping[str, object],
    ) -> dict[str, object]:
        """Run one Reviewer action in ``apply_review_action`` (v1.0.2.sql).

        The function writes the Observation change, its review_event, and its
        Audit Log entry in one transaction and returns ``{"outcome": ...}``.
        """
        self._validate_non_empty_id(actor, "actor")
        self._validate_non_empty_id(observation_uuid, "observation_uuid")
        result = self._rpc(
            "apply_review_action",
            {
                "p_operation": operation,
                "p_actor": actor,
                "p_observation_uuid": observation_uuid,
                "p_payload": dict(payload),
            },
        )
        if not isinstance(result, dict) or not isinstance(result.get("outcome"), str):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    @staticmethod
    def _extract_storage_paths(result: object) -> list[str]:
        if not isinstance(result, list):
            raise DatabaseError("Supabase returned an invalid response")
        paths: list[str] = []
        for item in result:
            if not isinstance(item, dict) or not isinstance(
                item.get("storage_path"), str
            ):
                raise DatabaseError("Supabase returned an invalid response")
            paths.append(item["storage_path"])
        return paths

    def _rpc(self, fn_name: str, params: Mapping[str, object]) -> object:
        try:
            return self._get_client().rpc(fn_name, dict(params)).execute().data
        except Exception as error:
            raise _database_error(error) from error

    @staticmethod
    def _build_select(columns: Sequence[str] | None) -> str:
        if columns is None:
            return "*"
        if not columns:
            raise ValueError("columns must not be empty when provided")
        return ",".join(column_to_db(column) for column in columns)

    @staticmethod
    def _normalize_filters(
        table: str,
        filters: FiltersInput | None,
    ) -> list[tuple[str, FilterOperator, object]]:
        if filters is None:
            return []
        if isinstance(filters, Mapping):
            items: Sequence[QueryFilter] = [
                QueryFilter(column=key, operator="eq", value=value)
                for key, value in filters.items()
            ]
        else:
            items = filters

        normalized: list[tuple[str, FilterOperator, object]] = []
        for item in items:
            if item.operator not in _VALID_OPERATORS:
                raise ValueError(f"unsupported filter operator: {item.operator}")
            db_column = column_to_db(item.column)
            if item.operator == "in":
                if not isinstance(item.value, (list, tuple, set, frozenset)) or not item.value:
                    raise ValueError("'in' filter requires a non-empty sequence")
            if item.operator in {"is", "is_not"}:
                if item.value is None:
                    db_value: object = "null"
                elif item.value is True:
                    db_value = "true"
                elif item.value is False:
                    db_value = "false"
                else:
                    raise ValueError(f"'{item.operator}' filter value must be None or bool")
            else:
                db_value = filter_value_to_db(table, item.column, item.value)
            normalized.append((db_column, item.operator, db_value))
        return normalized

    @staticmethod
    def _normalize_order(
        order_by: str | Sequence[tuple[str, bool]] | None,
        *,
        descending: bool,
    ) -> list[tuple[str, bool]]:
        if order_by is None:
            return []
        if isinstance(order_by, str):
            return [(column_to_db(order_by), descending)]
        return [(column_to_db(col), bool(is_desc)) for col, is_desc in order_by]

    @staticmethod
    def _apply_filters(
        query: Any,
        filters: Sequence[tuple[str, FilterOperator, object]],
    ) -> Any:
        for db_column, operator, db_value in filters:
            if operator == "in":
                query = query.in_(db_column, list(db_value))  # type: ignore[arg-type]
            elif operator == "is":
                query = query.is_(db_column, db_value)
            elif operator == "is_not":
                query = query.not_.is_(db_column, db_value)
            else:
                query = getattr(query, operator)(db_column, db_value)
        return query

    @staticmethod
    def _validate_row_list(result: object) -> list[dict[str, object]]:
        if not isinstance(result, list) or not all(
            isinstance(row, dict) for row in result
        ):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    @classmethod
    def _translate_rows(cls, table: str, result: object) -> list[dict[str, object]]:
        rows = cls._validate_row_list(result)
        try:
            return [row_to_api(table, row) for row in rows]
        except UnexpectedDatabaseEnumError as error:
            raise DatabaseError("Supabase returned an invalid response") from error

    @staticmethod
    def _validate_table(table: str) -> None:
        if _TABLE_NAME.fullmatch(table) is None:
            raise ValueError("invalid table name")

    @staticmethod
    def _validate_non_empty_id(value: str, name: str) -> None:
        if not isinstance(value, str) or not value or any(c.isspace() for c in value):
            raise ValueError(f"{name} must be a non-empty identifier")

    @staticmethod
    def _format_date(value: date | str, name: str) -> str:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, str) and _ISO_DATE.fullmatch(value):
            return value
        raise ValueError(f"{name} must be a date or YYYY-MM-DD string")
