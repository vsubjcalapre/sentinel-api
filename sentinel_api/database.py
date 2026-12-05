from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from sentinel_api.supabase_client import get_supabase

MAX_PAGE_SIZE = 100
MAX_BATCH_SIZE = 100
_TABLE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class DatabaseError(Exception):
    """Raised when the Supabase Database API cannot complete a request."""


class SupabaseDatabase:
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
