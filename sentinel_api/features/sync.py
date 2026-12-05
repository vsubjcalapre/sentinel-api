from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Mapping

from flask import Blueprint, request
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import request_session, require_roles
from sentinel_api.database import SupabaseDatabase
from sentinel_api.errors import AccessDenied, RequestConflict, ResourceNotFound
from sentinel_api.features.common import (
    database,
    pagination,
    parse_timestamp,
    parse_uuid,
    request_object,
    success,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import ADMIN, SIGNED_IN, TABLE_REGISTRY

blueprint = Blueprint("sync", __name__, url_prefix="/api/sync")


def _definition(table: str):
    definition = TABLE_REGISTRY.get(table)
    if definition is None or not definition.sync_pull:
        raise ResourceNotFound
    return definition


def _since_parameter() -> str | None:
    value = request.args.get("since")
    return parse_timestamp(value) if value else None


def _rpc_rows(result: object) -> tuple[list[dict[str, object]], bool]:
    if isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict):
        result = result[0]
    if not isinstance(result, dict):
        raise RuntimeError("The sync database function returned an invalid result.")
    rows = result.get("rows", [])
    has_more = result.get("has_more", False)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("The sync database function returned invalid rows.")
    return rows, has_more is True


def _visible_row(
    table: str,
    row: Mapping[str, object],
    account_uuid: str,
    role: str,
) -> dict[str, object]:
    definition = TABLE_REGISTRY[table]
    safe = {
        column: value
        for column, value in row.items()
        if column in definition.columns and column != "id"
    }

    if table == "observation":
        is_owner = safe.get("created_by") == account_uuid
        if role == "contributor" and not is_owner:
            for column in (
                "exact_location",
                "location_accuracy_m",
                "claimed_by",
                "created_by",
                "status_changed_at",
                "submitted_at",
            ):
                safe.pop(column, None)
            safe["observed_at"] = str(safe.get("observed_at", ""))[:10]
        else:
            safe.pop("created_by", None)
            safe.pop("claimed_by", None)
    elif table == "observation_media":
        safe.pop("created_by", None)
        safe.pop("storage_path", None)
    elif table == "profile":
        safe.pop("created_by", None)
    elif table in {"review_event", "ai_analysis"}:
        safe.pop("created_by", None)

    return safe


def _pull_table(
    table: str,
    *,
    account_uuid: str,
    role: str,
    limit: int,
    offset: int,
    since: str | None,
    database_client: SupabaseDatabase | None = None,
) -> dict[str, object]:
    client = database_client or database()
    result = client.call_rpc(
        "sync_pull_rows",
        {
            "p_table": table,
            "p_account": account_uuid,
            "p_role": role,
            "p_since": since,
            "p_limit": limit,
            "p_offset": offset,
        },
    )
    rows, has_more = _rpc_rows(result)
    return {
        "rows": [_visible_row(table, row, account_uuid, role) for row in rows],
        "next_offset": offset + len(rows) if has_more else None,
        "has_more": has_more,
    }


@blueprint.get("/<table>")
@require_roles(*SIGNED_IN)
def pull(table: str):
    definition = _definition(table)
    session = request_session()
    if session.role not in definition.read_roles:
        raise AccessDenied
    limit, offset = pagination()
    data = _pull_table(
        table,
        account_uuid=session.account_uuid,
        role=session.role,
        limit=limit,
        offset=offset,
        since=_since_parameter(),
    )
    return success(data, OperationCode.SYNC_PULL_READY)


@blueprint.get("/<table>/count")
@require_roles(*SIGNED_IN)
def count(table: str):
    definition = _definition(table)
    session = request_session()
    if session.role not in definition.read_roles:
        raise AccessDenied
    result = database().call_rpc(
        "sync_count_rows",
        {
            "p_table": table,
            "p_account": session.account_uuid,
            "p_role": session.role,
            "p_since": _since_parameter(),
        },
    )
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if isinstance(result, dict):
        result = result.get("count")
    if not isinstance(result, int) or result < 0:
        raise RuntimeError("The sync count function returned an invalid result.")
    return success({"table": table, "count": result}, OperationCode.SYNC_COUNT_READY)


@blueprint.post("/<table>")
@require_roles(*SIGNED_IN, consent_required=True)
def push(table: str):
    definition = _definition(table)
    session = request_session()
    if not definition.sync_push or session.role not in definition.write_roles:
        raise AccessDenied

    body = request_object()
    rows = body.get("rows")
    if not isinstance(rows, list) or len(rows) > 100:
        raise BadRequest("rows must be an array containing at most 100 records.")

    accepted_columns = (
        definition.columns - definition.server_managed - frozenset({"id"})
    ) | frozenset({"uuid"})
    normalized_rows: dict[str, dict[str, object]] = {}
    for candidate in rows:
        if not isinstance(candidate, dict):
            raise BadRequest("Every row must be a JSON object.")
        unknown = set(candidate) - accepted_columns
        if unknown:
            raise BadRequest("A row contains columns that cannot be synchronized.")
        row = dict(candidate)
        row_uuid = parse_uuid(row.get("uuid"))
        row["uuid"] = row_uuid
        if definition.change_column and definition.change_column not in row:
            raise BadRequest(f"{definition.change_column} is required.")
        if definition.change_column == "updated_at":
            row["updated_at"] = parse_timestamp(str(row["updated_at"]))
        previous = normalized_rows.get(row_uuid)
        if previous is not None and previous != row:
            raise BadRequest("The batch contains conflicting records for one UUID.")
        normalized_rows[row_uuid] = row

    result = database().call_rpc(
        "sync_push_batch",
        {
            "p_table": table,
            "p_account": session.account_uuid,
            "p_rows": list(normalized_rows.values()),
            "p_allowed_columns": sorted(accepted_columns),
            "p_parent_tables": dict(definition.parent_tables),
        },
    )
    if isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict):
        result = result[0]
    if not isinstance(result, dict):
        raise RuntimeError("The sync push function returned an invalid result.")
    if result.get("error") == "forbidden":
        raise AccessDenied
    if result.get("error") == "invalid_column":
        raise BadRequest("A row contains columns that cannot be synchronized.")
    if result.get("error") == "invalid_batch":
        raise BadRequest("The synchronization batch is invalid.")
    if result.get("error") == "conflict":
        raise RequestConflict

    pushed = result.get("rows", [])
    orphans = result.get("orphans", [])
    if not isinstance(pushed, list) or not isinstance(orphans, list):
        raise RuntimeError("The sync push function returned invalid results.")
    safe_rows = [
        {
            "uuid": item.get("uuid"),
            "status": item.get("status"),
            "row": _visible_row(table, item.get("row", {}), session.account_uuid, session.role),
        }
        for item in pushed
        if isinstance(item, dict)
    ]
    return success(
        {"rows": safe_rows, "orphans": orphans},
        OperationCode.SYNC_PUSH_READY,
    )


@blueprint.get("/full")
@require_roles(ADMIN)
def full_sync():
    session = request_session()
    limit, offset = pagination(default_limit=20, max_limit=100)
    since = _since_parameter()
    database_client = database()
    tables = [
        table
        for table, definition in TABLE_REGISTRY.items()
        if definition.sync_pull and session.role in definition.read_roles
    ]

    def pull_one(table: str):
        return table, _pull_table(
            table,
            account_uuid=session.account_uuid,
            role=session.role,
            limit=limit,
            offset=offset,
            since=since,
            database_client=database_client,
        )

    with ThreadPoolExecutor(max_workers=6) as executor:
        pages = dict(executor.map(pull_one, tables))
    return success(
        {"tables": pages, "limit": limit, "offset": offset},
        OperationCode.FULL_SYNC_COMPLETED,
    )
