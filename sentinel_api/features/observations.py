from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping

from flask import Blueprint, current_app
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import request_session, require_roles
from sentinel_api.database import DatabaseError
from sentinel_api.errors import AccessDenied, RequestConflict, ResourceNotFound
from sentinel_api.features.common import (
    database,
    get_row,
    pagination,
    parse_timestamp,
    parse_uuid,
    request_object,
    success,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import SIGNED_IN, TABLE_REGISTRY

blueprint = Blueprint("observations", __name__, url_prefix="/api")
OBSERVATION_WRITE_COLUMNS = (
    TABLE_REGISTRY["observation"].columns
    - TABLE_REGISTRY["observation"].server_managed
    - frozenset({"id"})
) | frozenset({"uuid"})
OBSERVATION_READ_COLUMNS = (
    "uuid,taxon_uuid,claimed_common_name,claimed_scientific_name,wildlife_category,"
    "observed_at,description,habitat_notes,behavior_notes,exact_location,"
    "location_accuracy_m,is_sensitive,status,submitted_at,created_at,updated_at,"
    "archived_at"
)
CATEGORIES = {"bird", "mammal", "reptile", "amphibian", "insect", "other"}


def _location(value: object) -> str:
    if not isinstance(value, dict) or value.get("type") != "Point":
        raise BadRequest("exact_location must be a GeoJSON Point.")
    coordinates = value.get("coordinates")
    if (
        not isinstance(coordinates, list)
        or len(coordinates) != 2
        or not all(isinstance(item, (int, float)) for item in coordinates)
    ):
        raise BadRequest("exact_location must contain longitude and latitude.")
    longitude, latitude = coordinates
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise BadRequest("exact_location is outside valid coordinate bounds.")
    return f"SRID=4326;POINT({longitude} {latitude})"


def _observation_payload(body: Mapping[str, object], *, creating: bool) -> dict[str, object]:
    allowed = OBSERVATION_WRITE_COLUMNS
    if set(body) - allowed:
        raise BadRequest("The request contains unsupported Observation fields.")
    payload = dict(body)
    if creating:
        payload["uuid"] = parse_uuid(payload.get("uuid"))
    if "wildlife_category" in payload and payload["wildlife_category"] not in CATEGORIES:
        raise BadRequest("wildlife_category is not supported.")
    if "exact_location" in payload:
        payload["exact_location"] = _location(payload["exact_location"])
    if "observed_at" in payload:
        payload["observed_at"] = parse_timestamp(str(payload["observed_at"]))
    if "updated_at" in payload:
        payload["updated_at"] = parse_timestamp(str(payload["updated_at"]))
    elif creating:
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    if "is_sensitive" in payload and not isinstance(payload["is_sensitive"], bool):
        raise BadRequest("is_sensitive must be a boolean.")
    if "location_accuracy_m" in payload:
        accuracy = payload["location_accuracy_m"]
        if not isinstance(accuracy, (int, float)) or accuracy < 0:
            raise BadRequest("location_accuracy_m must be a non-negative number.")
    return payload


def _safe_owner_row(row: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in row.items()
        if key in TABLE_REGISTRY["observation"].columns
        and key not in {"id", "created_by", "claimed_by"}
    }


def _push_observation(session, row: dict[str, object]):
    definition = TABLE_REGISTRY["observation"]
    result = database().call_rpc(
        "sync_push_batch",
        {
            "p_table": "observation",
            "p_account": session.account_uuid,
            "p_rows": [row],
            "p_allowed_columns": sorted(
                (definition.columns - definition.server_managed - {"id"}) | {"uuid"}
            ),
            "p_parent_tables": dict(definition.parent_tables),
        },
    )
    if isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict):
        result = result[0]
    if not isinstance(result, dict):
        raise RuntimeError("The Observation sync function returned an invalid result.")
    if result.get("error") == "forbidden":
        raise AccessDenied
    rows = result.get("rows", [])
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise RequestConflict
    return rows[0]


@blueprint.post("/observations")
@require_roles(*SIGNED_IN, consent_required=True)
def create_observation():
    session = request_session()
    body = request_object()
    payload = _observation_payload(body, creating=True)
    if "wildlife_category" not in payload or "observed_at" not in payload:
        raise BadRequest("wildlife_category and observed_at are required.")
    if "exact_location" not in payload:
        raise BadRequest("exact_location is required.")
    result = _push_observation(session, payload)
    ai_result = None
    try:
        from sentinel_api.features.ai_analysis import run_analysis

        ai_result, _completed = run_analysis(
            str(payload["uuid"]),
            session.account_uuid,
            session.role,
            payload,
        )
    except (DatabaseError, RuntimeError):
        current_app.logger.warning("AI suggestion was unavailable during submission.")
    status = 200 if result.get("status") in {"stale", "unchanged"} else 201
    return success(
        {
            "observation": _safe_owner_row(result.get("row", {})),
            "ai_analysis": ai_result,
        },
        OperationCode.OBSERVATION_CREATED,
        status,
    )


@blueprint.get("/observations/mine")
@require_roles(*SIGNED_IN)
def my_observations():
    session = request_session()
    limit, offset = pagination()
    rows = database().read_rows(
        "observation",
        filters=(("eq", "created_by", session.account_uuid),),
        order_by="updated_at",
        ascending=False,
        offset=offset,
        limit=limit,
        columns=OBSERVATION_READ_COLUMNS,
    )
    return success(
        {
            "rows": [_safe_owner_row(row) for row in rows],
            "limit": limit,
            "offset": offset,
        },
        OperationCode.OBSERVATION_LISTED,
    )


@blueprint.get("/my-observations/<observation_uuid>")
@require_roles(*SIGNED_IN)
def my_observation_detail(observation_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    rows = database().read_rows(
        "observation",
        filters=(("eq", "uuid", row_uuid), ("eq", "created_by", session.account_uuid)),
        limit=1,
        columns=OBSERVATION_READ_COLUMNS,
    )
    if not rows:
        raise ResourceNotFound
    return success(_safe_owner_row(rows[0]), OperationCode.OBSERVATION_LISTED)


@blueprint.patch("/observations/<observation_uuid>")
@require_roles(*SIGNED_IN, consent_required=True)
def update_observation(observation_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    body = request_object()
    if not body:
        raise BadRequest("At least one Observation field is required.")
    payload = _observation_payload(body, creating=False)
    payload.pop("uuid", None)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    current = get_row("observation", row_uuid, columns=OBSERVATION_READ_COLUMNS + ",created_by,claimed_by")
    if not current:
        raise ResourceNotFound
    if current.get("created_by") != session.account_uuid:
        raise AccessDenied
    if current.get("status") not in {"submitted", "needs_changes"} or current.get("claimed_by"):
        raise RequestConflict
    if all(current.get(key) == value for key, value in payload.items() if key != "updated_at"):
        return success(_safe_owner_row(current), OperationCode.OBSERVATION_UPDATED)
    updated = database().update_rows(
        "observation",
        payload,
        filters=(
            ("eq", "uuid", row_uuid),
            ("eq", "created_by", session.account_uuid),
            ("in_", "status", ["submitted", "needs_changes"]),
            ("is_", "claimed_by", "null"),
            ("eq", "updated_at", current.get("updated_at")),
        ),
    )
    if not updated:
        latest = get_row("observation", row_uuid, columns=OBSERVATION_READ_COLUMNS + ",created_by,claimed_by")
        if latest and all(latest.get(key) == value for key, value in payload.items() if key != "updated_at"):
            updated = [latest]
        else:
            raise RequestConflict
    return success(_safe_owner_row(updated[0]), OperationCode.OBSERVATION_UPDATED)


@blueprint.post("/observations/<observation_uuid>/withdraw")
@require_roles(*SIGNED_IN, consent_required=True)
def withdraw_observation(observation_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    current = get_row(
        "observation",
        row_uuid,
        columns=OBSERVATION_READ_COLUMNS + ",created_by,claimed_by",
    )
    if not current:
        raise ResourceNotFound
    if current.get("created_by") != session.account_uuid:
        raise AccessDenied
    if current.get("status") == "withdrawn":
        return success(_safe_owner_row(current), OperationCode.OBSERVATION_WITHDRAWN)
    if current.get("status") not in {"submitted", "needs_changes"} or current.get("claimed_by"):
        raise RequestConflict
    updated = database().update_rows(
        "observation",
        {
            "status": "withdrawn",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        filters=(
            ("eq", "uuid", row_uuid),
            ("eq", "created_by", session.account_uuid),
            ("in_", "status", ["submitted", "needs_changes"]),
            ("is_", "claimed_by", "null"),
        ),
    )
    if not updated:
        raise RequestConflict
    return success(_safe_owner_row(updated[0]), OperationCode.OBSERVATION_WITHDRAWN)
