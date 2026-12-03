from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sentinel_api.config import Settings

REQUEST_TIMEOUT_SECONDS = 3.0
MAX_PAGE_SIZE = 100
MAX_BATCH_SIZE = 100
_TABLE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class DatabaseError(Exception):
    """Raised when the Supabase Database API cannot complete a request."""


Transport = Callable[[Request, float], bytes]


def _urlopen_transport(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


class SupabaseDatabase:
    def __init__(
        self,
        base_url: str,
        anon_key: str,
        *,
        transport: Transport = _urlopen_transport,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._anon_key = anon_key
        self._transport = transport

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        transport: Transport = _urlopen_transport,
    ) -> SupabaseDatabase:
        base_url, anon_key = settings.require_supabase_configuration()
        return cls(base_url, anon_key, transport=transport)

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

        query = urlencode({"select": "*"})
        request = Request(
            f"{self._base_url}/rest/v1/{table}?{query}",
            headers=self._headers(bearer_token)
            | {
                "Range-Unit": "items",
                "Range": f"{offset}-{offset + limit - 1}",
            },
            method="GET",
        )
        payload = self._send(request)
        try:
            result = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise DatabaseError("Supabase returned an invalid response") from error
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

        query = urlencode({"on_conflict": "uuid"})
        headers = self._headers(bearer_token) | {
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }
        request = Request(
            f"{self._base_url}/rest/v1/{table}?{query}",
            data=json.dumps(list(unique_rows.values())).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        self._send(request)

    def _send(self, request: Request) -> bytes:
        try:
            return self._transport(request, REQUEST_TIMEOUT_SECONDS)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise DatabaseError("Supabase request failed") from error

    def _headers(self, bearer_token: str) -> dict[str, str]:
        return {
            "apikey": self._anon_key,
            "Authorization": f"Bearer {bearer_token}",
            "Accept": "application/json",
        }

    @staticmethod
    def _validate_table(table: str) -> None:
        if _TABLE_NAME.fullmatch(table) is None:
            raise ValueError("invalid table name")

    @staticmethod
    def _validate_bearer_token(token: str) -> None:
        if not token or any(character.isspace() for character in token):
            raise ValueError("a valid bearer token is required")
