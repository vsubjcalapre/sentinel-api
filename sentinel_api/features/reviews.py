from __future__ import annotations

from flask import Blueprint, request
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import request_session, require_roles
from sentinel_api.errors import AccessDenied, RequestConflict, ResourceNotFound
from sentinel_api.features.common import (
    database,
    pagination,
    parse_uuid,
    request_object,
    success,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import ADMIN, REVIEWER, REVIEW_STAFF

blueprint = Blueprint("reviews", __name__, url_prefix="/api")
REVIEW_COLUMNS = (
    "uuid,taxon_uuid,claimed_common_name,claimed_scientific_name,wildlife_category,"
    "observed_at,description,habitat_notes,behavior_notes,exact_location,"
    "location_accuracy_m,is_sensitive,status,claimed_by,submitted_at,created_by,"
    "created_at,updated_at"
)


def _idempotency_key() -> str:
    value = request.headers.get("Idempotency-Key", "")
    try:
        return parse_uuid(value, "Idempotency-Key")
    except BadRequest as error:
        raise BadRequest("A UUID Idempotency-Key header is required.") from error


def _review_context(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    account_uuids = list(
        {
            row["created_by"]
            for row in rows
            if isinstance(row.get("created_by"), str)
        }
    )
    observation_uuids = [
        row["uuid"] for row in rows if isinstance(row.get("uuid"), str)
    ]
    profiles = database().read_rows(
        "profile",
        filters=(("in_", "uuid", account_uuids),),
        limit=100,
        columns="uuid,display_name",
    ) if account_uuids else []
    analyses = database().read_rows(
        "ai_analysis",
        filters=(("in_", "observation_uuid", observation_uuids),),
        limit=100,
        columns="observation_uuid,analysis_type,structured_result,status,updated_at",
    ) if observation_uuids else []
    names = {
        profile["uuid"]: profile.get("display_name", "Contributor")
        for profile in profiles
        if isinstance(profile.get("uuid"), str)
    }
    analysis_by_observation = {
        analysis["observation_uuid"]: analysis
        for analysis in analyses
        if isinstance(analysis.get("observation_uuid"), str)
    }
    result: list[dict[str, object]] = []
    for row in rows:
        safe = {
            key: value
            for key, value in row.items()
            if key not in {"id", "created_by", "claimed_by"}
        }
        account_uuid = row.get("created_by")
        if isinstance(account_uuid, str):
            safe["contributor_display_name"] = names.get(
                account_uuid,
                "Contributor",
            )
        observation_uuid = row.get("uuid")
        if isinstance(observation_uuid, str):
            safe["ai_analysis"] = analysis_by_observation.get(observation_uuid)
        result.append(safe)
    return result


def _rpc_row(result: object) -> dict[str, object]:
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if isinstance(result, dict):
        if result.get("error") == "not_found":
            raise ResourceNotFound
        if result.get("error") == "forbidden":
            raise AccessDenied
        if result.get("error") == "conflict":
            raise RequestConflict
        row = result.get("row", result)
        if isinstance(row, dict):
            return row
    raise RuntimeError("The review database function returned an invalid result.")


@blueprint.get("/review/queue")
@require_roles(*REVIEW_STAFF)
def review_queue():
    session = request_session()
    limit, offset = pagination()
    rows = database().read_rows(
        "observation",
        filters=(
            ("in_", "status", ["submitted", "under_review"]),
            ("is_", "archived_at", "null"),
            ("neq", "created_by", session.account_uuid),
        ),
        order_by="submitted_at",
        offset=offset,
        limit=limit,
        columns=REVIEW_COLUMNS,
    )
    return success(
        {
            "rows": _review_context(rows),
            "limit": limit,
            "offset": offset,
        },
        OperationCode.REVIEW_QUEUE_READY,
    )


@blueprint.get("/review/observations/<observation_uuid>")
@require_roles(*REVIEW_STAFF)
def review_observation(observation_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    rows = database().read_rows(
        "observation",
        filters=(
            ("eq", "uuid", row_uuid),
            ("is_", "archived_at", "null"),
            ("neq", "created_by", session.account_uuid),
        ),
        limit=1,
        columns=REVIEW_COLUMNS,
    )
    if not rows:
        raise ResourceNotFound
    return success(_review_context(rows)[0], OperationCode.REVIEW_QUEUE_READY)


@blueprint.post("/observations/<observation_uuid>/claim")
@require_roles(*REVIEW_STAFF)
def claim_observation(observation_uuid: str):
    return _transition(
        observation_uuid,
        action="claim",
        operation_code=OperationCode.REVIEW_CLAIMED,
    )


@blueprint.post("/observations/<observation_uuid>/unclaim")
@require_roles(*REVIEW_STAFF)
def unclaim_observation(observation_uuid: str):
    return _transition(
        observation_uuid,
        action="unclaim",
        operation_code=OperationCode.REVIEW_UNCLAIMED,
    )


@blueprint.post("/observations/<observation_uuid>/decision")
@require_roles(*REVIEW_STAFF)
def decide_observation(observation_uuid: str):
    body = request_object()
    action = body.get("action")
    if action not in {"approve", "request_changes", "reject"}:
        raise BadRequest("action must be approve, request_changes, or reject.")
    reason = body.get("reason")
    if action in {"request_changes", "reject"} and (
        not isinstance(reason, str) or not reason.strip()
    ):
        raise BadRequest("A reason is required for this decision.")
    taxon_uuid = body.get("taxon_uuid")
    if action == "approve":
        taxon_uuid = parse_uuid(taxon_uuid, "taxon_uuid")
    elif taxon_uuid is not None:
        taxon_uuid = parse_uuid(taxon_uuid, "taxon_uuid")
    corrections = body.get("corrections")
    if corrections is not None and not isinstance(corrections, dict):
        raise BadRequest("corrections must be a JSON object.")
    return _transition(
        observation_uuid,
        action=action,
        operation_code=OperationCode.REVIEW_DECIDED,
        reason=reason,
        taxon_uuid=taxon_uuid,
        corrections=corrections,
    )


@blueprint.post("/observations/<observation_uuid>/sensitivity")
@require_roles(*REVIEW_STAFF)
def update_sensitivity(observation_uuid: str):
    body = request_object()
    sensitive = body.get("is_sensitive")
    if not isinstance(sensitive, bool) or set(body) != {"is_sensitive"}:
        raise BadRequest("is_sensitive must be the only boolean field.")
    session = request_session()
    result = database().call_rpc(
        "set_observation_sensitivity",
        {
            "p_observation": parse_uuid(observation_uuid, "observation_uuid"),
            "p_actor": session.account_uuid,
            "p_sensitive": sensitive,
            "p_idempotency_key": _idempotency_key(),
        },
    )
    row = _rpc_row(result)
    return success(_review_context([row])[0], OperationCode.SENSITIVITY_UPDATED)


def _transition(
    observation_uuid: str,
    *,
    action: str,
    operation_code: OperationCode,
    reason: object = None,
    taxon_uuid: object = None,
    corrections: object = None,
):
    session = request_session()
    body = request_object() if request.is_json else {}
    decision_actions = {"approve", "request_changes", "reject"}
    allowed = {"action", "reason", "taxon_uuid", "corrections"} if action in decision_actions else set()
    if set(body) - allowed:
        raise BadRequest("The request contains unsupported fields.")
    if action in decision_actions and body.get("action") != action:
        raise BadRequest("action does not match the requested decision.")
    result = database().call_rpc(
        "transition_observation",
        {
            "p_observation": parse_uuid(observation_uuid, "observation_uuid"),
            "p_actor": session.account_uuid,
            "p_role": session.role,
            "p_action": action,
            "p_reason": reason,
            "p_taxon": taxon_uuid,
            "p_corrections": corrections,
            "p_idempotency_key": _idempotency_key(),
        },
    )
    return success(_review_context([_rpc_row(result)])[0], operation_code)
