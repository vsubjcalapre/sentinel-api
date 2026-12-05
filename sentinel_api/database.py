from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from sentinel_api.supabase_client import get_supabase

MAX_PAGE_SIZE = 100
MAX_BATCH_SIZE = 100
_TABLE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class DatabaseError(Exception):
    """Raised when the Supabase Database API cannot complete a request."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class SupabaseDatabase:
    def read_rows(
        self,
        table: str,
        *,
        filters: Sequence[tuple[str, str, object]] = (),
        offset: int = 0,
        limit: int = 50,
        order_by: str | None = None,
        ascending: bool = True,
        columns: str = "*",
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")

        try:
            query = get_supabase(require_server_key=True).table(table).select(columns)
            for operation, column, value in filters:
                if _TABLE_NAME.fullmatch(column) is None:
                    raise ValueError("invalid filter column")
                if operation not in {"eq", "neq", "gt", "gte", "lt", "lte", "is_", "in_"}:
                    raise ValueError("invalid filter operation")
                query = getattr(query, operation)(column, value)
            if order_by is not None:
                self._validate_table(order_by)
                query = query.order(order_by, desc=not ascending)
            query = query.range(offset, offset + limit - 1)
            result = query.execute().data
        except ValueError:
            raise
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        if not isinstance(result, list) or not all(
            isinstance(row, dict) for row in result
        ):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def count_rows(
        self,
        table: str,
        *,
        filters: Sequence[tuple[str, str, object]] = (),
    ) -> int:
        self._validate_table(table)
        try:
            query = (
                get_supabase(require_server_key=True)
                .table(table)
                .select("uuid", count="exact", head=True)
            )
            for operation, column, value in filters:
                if _TABLE_NAME.fullmatch(column) is None:
                    raise ValueError("invalid filter column")
                if operation not in {"eq", "neq", "gt", "gte", "lt", "lte", "is_", "in_"}:
                    raise ValueError("invalid filter operation")
                query = getattr(query, operation)(column, value)
            count = query.execute().count
        except ValueError:
            raise
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        if not isinstance(count, int) or count < 0:
            raise DatabaseError("Supabase returned an invalid count")
        return count

    def insert_row(
        self,
        table: str,
        row: Mapping[str, object],
    ) -> dict[str, object] | None:
        self._validate_table(table)
        try:
            result = (
                get_supabase(require_server_key=True)
                .table(table)
                .insert(dict(row))
                .select("*")
                .execute()
            )
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        data = result.data
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        return None

    def upsert_row(
        self,
        table: str,
        row: Mapping[str, object],
        *,
        on_conflict: str,
    ) -> dict[str, object] | None:
        self._validate_table(table)
        if not on_conflict or any(
            _TABLE_NAME.fullmatch(column) is None
            for column in on_conflict.split(",")
        ):
            raise ValueError("invalid conflict target")
        try:
            result = (
                get_supabase(require_server_key=True)
                .table(table)
                .upsert(
                    dict(row),
                    on_conflict=on_conflict,
                    ignore_duplicates=False,
                )
                .select("*")
                .execute()
            )
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        data = result.data
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        return None

    def update_rows(
        self,
        table: str,
        values: Mapping[str, object],
        *,
        filters: Sequence[tuple[str, str, object]],
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        try:
            query = get_supabase(require_server_key=True).table(table).update(dict(values))
            for operation, column, value in filters:
                if _TABLE_NAME.fullmatch(column) is None:
                    raise ValueError("invalid filter column")
                if operation not in {"eq", "neq", "gt", "gte", "lt", "lte", "is_", "in_"}:
                    raise ValueError("invalid filter operation")
                query = getattr(query, operation)(column, value)
            result = query.select("*").execute().data
        except ValueError:
            raise
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        if not isinstance(result, list) or not all(
            isinstance(row, dict) for row in result
        ):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def call_rpc(
        self,
        function: str,
        parameters: Mapping[str, object],
    ) -> object:
        self._validate_table(function)
        try:
            return get_supabase(require_server_key=True).rpc(
                function,
                dict(parameters),
            ).execute().data
        except Exception as error:
            code = getattr(error, "code", None)
            raise DatabaseError(
                "Supabase request failed",
                code=code if isinstance(code, str) else None,
            ) from error

    def list_page(
        self,
        table: str,
        *,
        bearer_token: str,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        self._validate_table(table)
        self._validate_bearer_token(bearer_token)
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")

        try:
            query = (
                get_supabase(require_server_key=True)
                .table(table)
                .select("*")
                .range(offset, offset + limit - 1)
            )
            query.headers["Authorization"] = f"Bearer {bearer_token}"
            result = query.execute().data
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error
        if not isinstance(result, list) or not all(
            isinstance(row, dict) for row in result
        ):
            raise DatabaseError("Supabase returned an invalid response")
        return result

    def upsert_batch(
        self,
        table: str,
        rows: Sequence[Mapping[str, object]],
        *,
        bearer_token: str,
    ) -> None:
        self._validate_table(table)
        self._validate_bearer_token(bearer_token)
        if len(rows) > MAX_BATCH_SIZE:
            raise ValueError(f"batch size must not exceed {MAX_BATCH_SIZE}")
        if not rows:
            return

        unique_rows: dict[str, Mapping[str, object]] = {}
        for row in rows:
            row_uuid = row.get("uuid")
            if not isinstance(row_uuid, str) or not row_uuid:
                raise ValueError("every row must have a non-empty uuid")
            existing = unique_rows.get(row_uuid)
            if existing is not None and dict(existing) != dict(row):
                raise ValueError("batch contains conflicting rows for the same uuid")
            unique_rows[row_uuid] = row

        try:
            query = (
                get_supabase(require_server_key=True)
                .table(table)
                .upsert(
                    list(unique_rows.values()),
                    on_conflict="uuid",
                    ignore_duplicates=False,
                )
            )
            query.headers["Authorization"] = f"Bearer {bearer_token}"
            query.execute()
        except Exception as error:
            raise DatabaseError("Supabase request failed") from error

    @staticmethod
    def _validate_table(table: str) -> None:
        if _TABLE_NAME.fullmatch(table) is None:
            raise ValueError("invalid table name")

    @staticmethod
    def _validate_bearer_token(token: str) -> None:
        if not token or any(character.isspace() for character in token):
            raise ValueError("a valid bearer token is required")
