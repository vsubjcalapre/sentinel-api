"""Reviewer workflow: Review Queue, Claim, decisions, and sensitivity (issue #11).

Every write goes through ``apply_audited_review_action``, which runs the
``apply_review_action`` database function (migration v1.0.2). That function
rechecks role, Consent, Claim, and status, and writes the Observation change,
its review_event, and its Audit Log entry in one transaction. This module
validates input, maps the function's outcome to an API error, and builds the
Reviewer projections. Reviewers see Contributors by display name only: no
account ids, emails, or other Reviewers' ids are ever returned.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sentinel_api.ai_analysis import project_ai_analysis
from sentinel_api.audit import apply_audited_review_action
from sentinel_api.auth import InsufficientRoleError
from sentinel_api.database import MAX_PAGE_SIZE, DatabaseError, QueryFilter
from sentinel_api.errors import (
    ClaimRequiredError,
    ObservationAlreadyClaimedError,
    ObservationInvalidStatusError,
    ObservationNotFoundError,
    ReasonRequiredError,
    SelfClaimNotAllowedError,
    TaxonRequiredError,
    ValidationError,
)
from sentinel_api.observations import _load_media
from sentinel_api.public_exploration import (
    _parse_point,
    _to_manila_date,
    parse_pagination,
    project_taxon_summary,
)
from sentinel_api.translation import OBSERVATION_STATUS_DB_TO_API

DEFAULT_REVIEW_QUEUE_LIMIT = 50
REASON_MAX_LENGTH = 1000
ANONYMOUS_CONTRIBUTOR = "Anonymous Contributor"
# API statuses an Observation can have while it waits in the Review Queue.
QUEUE_STATUSES: tuple[str, ...] = ("pending", "claimed")
MAX_REVIEW_HISTORY = 100

_REFUSED_CHARACTER_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})
_OBSERVATION_COLUMNS: tuple[str, ...] = (
    "uuid",
    "taxonUuid",
    "claimedCommonName",
    "claimedScientificName",
    "wildlifeCategory",
    "observedAt",
    "description",
    "habitatNotes",
    "behaviorNotes",
    "exactLocation",
    "locationAccuracyM",
    "isSensitive",
    "status",
    "claimedBy",
    "submittedAt",
    "statusChangedAt",
    "createdBy",
)
_TAXON_COLUMNS: tuple[str, ...] = (
    "uuid",
    "commonName",
    "scientificName",
    "category",
    "isSensitiveDefault",
)
_AI_COLUMNS: tuple[str, ...] = (
    "uuid",
    "observationUuid",
    "analysisType",
    "status",
    "provider",
    "model",
    "structuredResult",
    "updatedAt",
)

# Outcome the database function returns on success, per operation.
_SUCCESS_OUTCOMES: Mapping[str, str] = {
    "claim": "claimed",
    "unclaim": "unclaimed",
    "approve": "approved",
    "request_changes": "changes_requested",
    "reject": "rejected",
    "set_sensitivity": "sensitivity_updated",
}
_OUTCOME_ERRORS: Mapping[str, type[Exception]] = {
    "forbidden": InsufficientRoleError,
    "not_found": ObservationNotFoundError,
    "self_claim": SelfClaimNotAllowedError,
    "already_claimed": ObservationAlreadyClaimedError,
    "claim_required": ClaimRequiredError,
    "invalid_status": ObservationInvalidStatusError,
    "reason_required": ReasonRequiredError,
    "taxon_required": TaxonRequiredError,
}


# ---- Request parsing -----------------------------------------------------------


def _request_object(body: object, allowed: frozenset[str]) -> Mapping[str, Any]:
    """An absent body counts as ``{}``; anything else must be a JSON object."""
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise ValidationError("request body must be a JSON object")
    if not set(body).issubset(allowed):
        raise ValidationError("request body contains unknown fields")
    return body


def _parse_taxon_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValidationError("taxonId must be a UUID")
    try:
        return str(UUID(value))
    except ValueError as error:
        raise ValidationError("taxonId must be a UUID") from error


def _parse_reason(fields: Mapping[str, Any]) -> str:
    value = fields.get("reason")
    if value is None:
        raise ReasonRequiredError
    if not isinstance(value, str):
        raise ValidationError("reason must be a string")
    reason = value.strip()
    if not reason:
        raise ReasonRequiredError
    if len(reason) > REASON_MAX_LENGTH:
        raise ValidationError("reason must be at most 1000 characters")
    if any(unicodedata.category(character) in _REFUSED_CHARACTER_CATEGORIES for character in reason):
        raise ValidationError("reason must not contain control characters")
    return reason


def parse_empty_request(body: object) -> dict[str, object]:
    """Claim and unclaim take no fields."""
    _request_object(body, frozenset())
    return {}


def parse_approve_request(body: object) -> dict[str, object]:
    fields = _request_object(body, frozenset({"taxonId"}))
    if "taxonId" in fields:
        return {"taxon_uuid": _parse_taxon_id(fields["taxonId"])}
    return {}


def parse_request_changes_request(body: object) -> dict[str, object]:
    fields = _request_object(body, frozenset({"reason", "taxonId"}))
    payload: dict[str, object] = {"reason": _parse_reason(fields)}
    if "taxonId" in fields:
        payload["taxon_uuid"] = _parse_taxon_id(fields["taxonId"])
    return payload


def parse_reject_request(body: object) -> dict[str, object]:
    fields = _request_object(body, frozenset({"reason"}))
    return {"reason": _parse_reason(fields)}


def parse_sensitivity_request(body: object) -> dict[str, object]:
    fields = _request_object(body, frozenset({"isSensitive"}))
    value = fields.get("isSensitive")
    if not isinstance(value, bool):
        raise ValidationError("isSensitive must be a boolean")
    return {"is_sensitive": value}


# ---- Writes ----------------------------------------------------------------------


def _canonical_observation_uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ObservationNotFoundError from error


def _api_status(value: object) -> str:
    status = OBSERVATION_STATUS_DB_TO_API.get(str(value))
    if status is None:
        raise DatabaseError("Review action returned an invalid status")
    return status


def apply_review(
    db: Any,
    *,
    operation: str,
    reviewer_uuid: str,
    observation_uuid: str,
    payload: Mapping[str, object],
) -> dict[str, object]:
    """Run one Reviewer action and return ``{id, status}`` (plus sensitivity)."""
    canonical_uuid = _canonical_observation_uuid(observation_uuid)
    result = apply_audited_review_action(
        db,
        operation=operation,
        actor=reviewer_uuid,
        observation_uuid=canonical_uuid,
        payload=payload,
    )
    outcome = result.get("outcome")
    error = _OUTCOME_ERRORS.get(str(outcome))
    if error is not None:
        raise error
    if outcome == "taxon_not_found":
        raise ValidationError("taxonId is not an active Taxon")
    if outcome != _SUCCESS_OUTCOMES.get(operation):
        raise DatabaseError("Review action returned an invalid result")

    data: dict[str, object] = {
        "id": canonical_uuid,
        "status": _api_status(result.get("status")),
    }
    if operation == "set_sensitivity":
        is_sensitive = result.get("isSensitive")
        if not isinstance(is_sensitive, bool):
            raise DatabaseError("Review action returned an invalid result")
        data["isSensitive"] = is_sensitive
    return data


# ---- Reads -----------------------------------------------------------------------


def list_review_queue(
    db: Any,
    storage: Any,
    *,
    reviewer_uuid: str,
    args: Mapping[str, str],
) -> list[dict[str, object]]:
    """Observations waiting for review, oldest first, never the caller's own."""
    limit, offset = parse_pagination(args, default_limit=DEFAULT_REVIEW_QUEUE_LIMIT)
    status = args.get("status")
    if status is not None and status not in QUEUE_STATUSES:
        raise ValidationError("status must be pending or claimed")
    statuses = [status] if status else list(QUEUE_STATUSES)
    rows = db.list_page(
        "observation",
        filters=[
            QueryFilter("status", "in", statuses),
            QueryFilter("createdBy", "neq", reviewer_uuid),
            QueryFilter("archivedAt", "is", None),
        ],
        columns=_OBSERVATION_COLUMNS,
        order_by=[("submittedAt", False), ("uuid", False)],
        offset=offset,
        limit=limit,
    )
    return _project(db, storage, rows, reviewer_uuid=reviewer_uuid, detail=False)


def get_review_observation(
    db: Any,
    storage: Any,
    *,
    reviewer_uuid: str,
    observation_uuid: str,
) -> dict[str, object]:
    canonical_uuid = _canonical_observation_uuid(observation_uuid)
    row = db.get_one(
        "observation",
        filters=[
            QueryFilter("uuid", "eq", canonical_uuid),
            QueryFilter("archivedAt", "is", None),
        ],
        columns=_OBSERVATION_COLUMNS,
    )
    if row is None:
        raise ObservationNotFoundError
    return _project(db, storage, [row], reviewer_uuid=reviewer_uuid, detail=True)[0]


def _load_taxa(db: Any, rows: Sequence[Mapping[str, object]]) -> dict[str, dict[str, object]]:
    taxon_uuids = sorted({str(row["taxonUuid"]) for row in rows if row.get("taxonUuid")})
    if not taxon_uuids:
        return {}
    taxa = db.list_page(
        "taxon",
        filters=[QueryFilter("uuid", "in", taxon_uuids)],
        columns=_TAXON_COLUMNS,
        offset=0,
        limit=MAX_PAGE_SIZE,
    )
    return {str(taxon["uuid"]): project_taxon_summary(taxon) for taxon in taxa}


def _load_display_names(db: Any, rows: Sequence[Mapping[str, object]]) -> dict[str, str]:
    account_uuids = sorted({str(row["createdBy"]) for row in rows if row.get("createdBy")})
    if not account_uuids:
        return {}
    profiles = db.list_page(
        "profile",
        filters=[QueryFilter("uuid", "in", account_uuids)],
        columns=("uuid", "displayName"),
        offset=0,
        limit=MAX_PAGE_SIZE,
    )
    return {
        str(profile["uuid"]): str(profile["displayName"])
        for profile in profiles
        if isinstance(profile.get("displayName"), str) and profile["displayName"]
    }


def _load_ai_analysis(db: Any, observation_uuid: str) -> dict[str, object] | None:
    rows = db.list_page(
        "ai_analysis",
        filters=[
            QueryFilter("observationUuid", "eq", observation_uuid),
            QueryFilter("analysisType", "eq", "species_suggestion"),
        ],
        columns=_AI_COLUMNS,
        order_by=[("updatedAt", True)],
        offset=0,
        limit=1,
    )
    return project_ai_analysis(rows[0]) if rows else None


def _load_history(db: Any, observation_uuid: str, reviewer_uuid: str) -> list[dict[str, object]]:
    rows = db.list_page(
        "review_event",
        filters=[QueryFilter("observationUuid", "eq", observation_uuid)],
        columns=(
            "action",
            "reason",
            "corrections",
            "previousStatus",
            "newStatus",
            "createdBy",
            "createdAt",
        ),
        order_by=[("createdAt", False)],
        offset=0,
        limit=MAX_REVIEW_HISTORY,
    )
    return [
        {
            "action": row.get("action"),
            "reason": row.get("reason"),
            "corrections": row.get("corrections"),
            "previousStatus": row.get("previousStatus"),
            "newStatus": row.get("newStatus"),
            "byMe": row.get("createdBy") == reviewer_uuid,
            "createdAt": row.get("createdAt"),
        }
        for row in rows
    ]


def _signed_photo_urls(
    storage: Any,
    media_by_observation: Mapping[str, list[dict[str, object]]],
    *,
    first_only: bool,
) -> dict[str, list[str]]:
    """Signed read URLs per Observation; only EXIF-stripped media is signed."""
    chosen: dict[str, list[dict[str, object]]] = {
        observation_uuid: (media[:1] if first_only else media)
        for observation_uuid, media in media_by_observation.items()
    }
    items = [
        (str(media["storagePath"]), media.get("exifStrippedAt"))
        for media_rows in chosen.values()
        for media in media_rows
        if isinstance(media.get("storagePath"), str) and media.get("exifStrippedAt")
    ]
    signed: dict[str, str] = {}
    for start in range(0, len(items), MAX_PAGE_SIZE):
        signed.update(storage.create_signed_read_urls(items[start : start + MAX_PAGE_SIZE]))
    return {
        observation_uuid: [
            signed[str(media["storagePath"])]
            for media in media_rows
            if str(media.get("storagePath")) in signed
        ]
        for observation_uuid, media_rows in chosen.items()
    }


def _project(
    db: Any,
    storage: Any,
    rows: Sequence[Mapping[str, object]],
    *,
    reviewer_uuid: str,
    detail: bool,
) -> list[dict[str, object]]:
    if not rows:
        return []
    uuids = [str(row["uuid"]) for row in rows]
    taxa = _load_taxa(db, rows)
    names = _load_display_names(db, rows)
    photos = _signed_photo_urls(storage, _load_media(db, uuids), first_only=not detail)

    result: list[dict[str, object]] = []
    for row in rows:
        observation_uuid = str(row["uuid"])
        latitude, longitude = _parse_point(row.get("exactLocation"))
        taxon_uuid = row.get("taxonUuid")
        created_by = row.get("createdBy")
        photo_urls = photos.get(observation_uuid, [])
        item: dict[str, object] = {
            "id": observation_uuid,
            "status": row.get("status"),
            "taxon": taxa.get(str(taxon_uuid)) if taxon_uuid else None,
            "claimedName": row.get("claimedCommonName"),
            "claimedScientificName": row.get("claimedScientificName"),
            "wildlifeCategory": row.get("wildlifeCategory"),
            "observedOn": _to_manila_date(row.get("observedAt")),
            "observedAt": row.get("observedAt"),
            "submittedAt": row.get("submittedAt"),
            "exactLocation": {"latitude": latitude, "longitude": longitude},
            "locationAccuracyM": row.get("locationAccuracyM"),
            "isSensitive": bool(row.get("isSensitive")),
            "contributorName": names.get(str(created_by), ANONYMOUS_CONTRIBUTOR)
            if created_by
            else ANONYMOUS_CONTRIBUTOR,
            "isClaimed": bool(row.get("claimedBy")),
            "claimedByMe": row.get("claimedBy") == reviewer_uuid,
            "isOwn": created_by == reviewer_uuid,
            "thumbnailUrl": photo_urls[0] if photo_urls else None,
        }
        if detail:
            item.update(
                {
                    "description": row.get("description"),
                    "habitatNotes": row.get("habitatNotes"),
                    "behaviorNotes": row.get("behaviorNotes"),
                    "statusChangedAt": row.get("statusChangedAt"),
                    "photoUrls": photo_urls,
                    "aiAnalysis": _load_ai_analysis(db, observation_uuid),
                    "reviewHistory": _load_history(db, observation_uuid, reviewer_uuid),
                }
            )
        result.append(item)
    return result


__all__ = [
    "DEFAULT_REVIEW_QUEUE_LIMIT",
    "QUEUE_STATUSES",
    "REASON_MAX_LENGTH",
    "apply_review",
    "get_review_observation",
    "list_review_queue",
    "parse_approve_request",
    "parse_empty_request",
    "parse_reject_request",
    "parse_request_changes_request",
    "parse_sensitivity_request",
]
