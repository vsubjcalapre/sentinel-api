from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import request_session, require_roles
from sentinel_api.errors import RequestConflict, ResourceNotFound
from sentinel_api.features.common import (
    database,
    parse_uuid,
    request_object,
    success,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import SIGNED_IN

blueprint = Blueprint("profile", __name__, url_prefix="/api")

PROFILE_COLUMNS = (
    "uuid,display_name,role,public_attribution_enabled,consent_notice_uuid,"
    "consent_given_at,license_accepted_at,updated_at"
)


def _profile(account_uuid: str) -> dict[str, object]:
    rows = database().read_rows(
        "profile",
        filters=(("eq", "uuid", account_uuid), ("is_", "archived_at", "null")),
        limit=1,
        columns=PROFILE_COLUMNS,
    )
    if not rows:
        raise ResourceNotFound
    return rows[0]


@blueprint.get("/profile")
@require_roles(*SIGNED_IN)
def get_profile():
    session = request_session()
    profile = _profile(session.account_uuid)
    profile["consent_current"] = session.consent_current
    return success(profile, OperationCode.PUBLIC_DATA_READY)


@blueprint.patch("/profile")
@require_roles(*SIGNED_IN, consent_required=True)
def update_profile():
    session = request_session()
    body = request_object()
    allowed = {"display_name", "public_attribution_enabled"}
    if not body or set(body) - allowed:
        raise BadRequest("Only display_name and public_attribution_enabled may be changed.")
    if "display_name" in body:
        name = body["display_name"]
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise BadRequest("display_name must contain 1 to 80 characters.")
        body["display_name"] = name.strip()
    if "public_attribution_enabled" in body and not isinstance(
        body["public_attribution_enabled"], bool
    ):
        raise BadRequest("public_attribution_enabled must be a boolean.")

    current = _profile(session.account_uuid)
    changes = {
        key: value
        for key, value in body.items()
        if current.get(key) != value
    }
    if changes:
        changes["updated_at"] = datetime.now(timezone.utc).isoformat()
        updated = database().update_rows(
            "profile",
            changes,
            filters=(
                ("eq", "uuid", session.account_uuid),
                ("is_", "archived_at", "null"),
            ),
        )
        if not updated:
            raise ResourceNotFound
        current = updated[0]
    current.pop("id", None)
    current.pop("created_by", None)
    current["consent_current"] = session.consent_current
    return success(current, OperationCode.PROFILE_UPDATED)


@blueprint.post("/onboarding/consent")
@require_roles(*SIGNED_IN)
def record_consent():
    session = request_session()
    body = request_object()
    expected = {
        "notice_uuid",
        "display_name",
        "public_attribution_enabled",
        "accept_license",
    }
    if set(body) != expected:
        raise BadRequest("The consent payload is incomplete or contains unsupported fields.")
    notice_uuid = parse_uuid(body["notice_uuid"], "notice_uuid")
    display_name = body["display_name"]
    attribution = body["public_attribution_enabled"]
    if (
        not isinstance(display_name, str)
        or not display_name.strip()
        or len(display_name.strip()) > 80
    ):
        raise BadRequest("display_name must contain 1 to 80 characters.")
    if not isinstance(attribution, bool) or body["accept_license"] is not True:
        raise BadRequest("The current Privacy Notice and CC BY-NC 4.0 license must be accepted.")

    notices = database().read_rows(
        "privacy_notice",
        filters=(("eq", "uuid", notice_uuid),),
        limit=1,
        columns="uuid,effective_at",
    )
    if not notices:
        raise RequestConflict
    latest = database().read_rows(
        "privacy_notice",
        filters=(("lte", "effective_at", datetime.now(timezone.utc).isoformat()),),
        order_by="effective_at",
        ascending=False,
        limit=1,
        columns="uuid",
    )
    if not latest or latest[0].get("uuid") != notice_uuid:
        raise RequestConflict

    result = database().call_rpc(
        "record_consent",
        {
            "p_account": session.account_uuid,
            "p_notice": notice_uuid,
            "p_display_name": display_name.strip(),
            "p_attribution_enabled": attribution,
        },
    )
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if isinstance(result, dict):
        if result.get("error") == "stale_notice":
            raise RequestConflict
        if result.get("error") == "not_found":
            raise ResourceNotFound
        profile = dict(result)
    else:
        profile = _profile(session.account_uuid)
    profile.pop("id", None)
    profile.pop("created_by", None)
    profile["consent_current"] = True
    return success(profile, OperationCode.CONSENT_RECORDED)
