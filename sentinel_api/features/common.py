from __future__ import annotations

from datetime import datetime
from typing import Mapping
from uuid import UUID

from flask import current_app, jsonify, request
from werkzeug.exceptions import BadRequest

from sentinel_api.database import SupabaseDatabase
from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OperationCode


def database() -> SupabaseDatabase:
    return current_app.config["DATABASE"]


def success(
    data: object,
    code: OperationCode,
    status: int = 200,
):
    return jsonify(make_envelope(data, code)), status


def request_object() -> dict[str, object]:
    body = request.get_json(silent=False)
    if not isinstance(body, dict):
        raise BadRequest("A JSON object is required.")
    return body


def parse_uuid(value: object, field: str = "uuid") -> str:
    if not isinstance(value, str):
        raise BadRequest(f"{field} must be a UUID.")
    try:
        return str(UUID(value))
    except ValueError as error:
        raise BadRequest(f"{field} must be a UUID.") from error


def parse_timestamp(value: str) -> str:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise BadRequest("since must be an ISO-8601 timestamp.") from error
    if parsed.tzinfo is None:
        raise BadRequest("since must include a timezone.")
    return parsed.isoformat()


def pagination(
    *,
    default_limit: int = 50,
    max_limit: int = 100,
) -> tuple[int, int]:
    try:
        limit = int(request.args.get("limit", default_limit))
        offset = int(request.args.get("offset", "0"))
    except ValueError as error:
        raise BadRequest("limit and offset must be integers.") from error
    if not 1 <= limit <= max_limit or offset < 0:
        raise BadRequest("limit must be 1..100 and offset must be non-negative.")
    return limit, offset


def mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def get_row(
    table: str,
    row_uuid: str,
    *,
    columns: str = "*",
) -> dict[str, object] | None:
    rows = database().read_rows(
        table,
        filters=(("eq", "uuid", row_uuid),),
        limit=1,
        columns=columns,
    )
    return rows[0] if rows else None
