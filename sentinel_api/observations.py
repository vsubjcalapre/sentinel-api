from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sentinel_api.ai_analysis import (
    AiRateLimiter,
    SpeciesSuggestionProvider,
    project_ai_analysis,
    run_species_suggestion,
)
from sentinel_api.audit import (
    AuditAction,
    AuditEntityType,
    apply_audited_observation_action,
    record_audit_event,
)
from sentinel_api.database import DatabaseError, MAX_PAGE_SIZE, QueryFilter
from sentinel_api.errors import (
    ObservationConflictError,
    ObservationInvalidStatusError,
    ObservationMediaNotReadyError,
    ObservationNotFoundError,
    ValidationError,
)
from sentinel_api.observation_media import strip_image_metadata
from sentinel_api.public_exploration import (
    _parse_point,
    _to_manila_date,
    parse_pagination,
    project_taxon_summary,
)
from sentinel_api.storage import (
    MAX_OBJECT_BYTES,
    SignedUploadUrl,
    StorageError,
    StorageObjectNotFoundError,
)
from sentinel_api.translation import WILDLIFE_CATEGORIES

DEFAULT_MY_OBSERVATIONS_LIMIT = 50
MAX_OBSERVATION_MEDIA = 5
SIGNED_UPLOAD_URL_LIFETIME = timedelta(hours=2)
_MANILA_TZ = timezone(timedelta(hours=8))
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_OBSERVATION_COLUMNS = (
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
    "updatedAt",
)
_MEDIA_COLUMNS = (
    "uuid",
    "observationUuid",
    "storagePath",
    "fileType",
    "fileSize",
    "exifStrippedAt",
    "createdAt",
)
_ALLOWED_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_LOG = logging.getLogger(__name__)


def parse_upload_request(payload: object) -> tuple[str, int]:
    body = _request_object(payload, {"fileType", "fileSize"}, {"fileType", "fileSize"})
    file_type = body["fileType"]
    file_size = body["fileSize"]
    if not isinstance(file_type, str) or file_type not in _ALLOWED_MEDIA_TYPES:
        raise ValidationError("unsupported photo type")
    if (
        isinstance(file_size, bool)
        or not isinstance(file_size, int)
        or not 1 <= file_size <= MAX_OBJECT_BYTES
    ):
        raise ValidationError("photo size must be between 1 byte and 10 MB")
    return file_type, file_size


def parse_create_observation_request(payload: object) -> tuple[str, dict[str, object], list[str]]:
    allowed = {
        "clientUuid",
        "taxonId",
        "claimedName",
        "claimedScientificName",
        "wildlifeCategory",
        "observedOn",
        "observedAt",
        "exactLocation",
        "locationAccuracyM",
        "isSensitive",
        "fieldNotes",
        "description",
        "habitatNotes",
        "behaviorNotes",
        "mediaIds",
    }
    body = _request_object(payload, allowed, {"clientUuid", "wildlifeCategory", "isSensitive", "mediaIds"})
    client_uuid = _canonical_uuid(body["clientUuid"], "clientUuid")
    values, media_ids = _parse_observation_fields(body, partial=False)
    return client_uuid, values, media_ids


def parse_update_observation_request(
    payload: object,
) -> tuple[dict[str, object], list[str] | None]:
    allowed = {
        "taxonId",
        "claimedName",
        "claimedScientificName",
        "wildlifeCategory",
        "observedOn",
        "observedAt",
        "exactLocation",
        "locationAccuracyM",
        "isSensitive",
        "fieldNotes",
        "description",
        "habitatNotes",
        "behaviorNotes",
        "mediaIds",
    }
    body = _request_object(payload, allowed, set())
    values, media_ids = _parse_observation_fields(body, partial=True)
    if not values and media_ids is None:
        raise ValidationError("at least one Observation field must be updated")
    return values, media_ids


def create_upload(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    file_type: str,
    file_size: int,
    now: datetime | None = None,
) -> dict[str, object]:
    media_uuid = str(uuid4())
    storage_path = f"observations/{media_uuid}"
    signed: SignedUploadUrl = storage.create_signed_upload_url(storage_path)
    issued_at = _utc_now(now)
    expires_at = issued_at + SIGNED_UPLOAD_URL_LIFETIME
    db.insert(
        "observation_media",
        {
            "uuid": media_uuid,
            "observationUuid": None,
            "storagePath": storage_path,
            "fileType": file_type,
            "fileSize": file_size,
            "createdBy": account_uuid,
        },
    )
    record_audit_event(
        db,
        actor=account_uuid,
        action=AuditAction.UPLOAD_URL_ISSUED,
        entity_type=AuditEntityType.OBSERVATION_MEDIA,
        entity_uuid=media_uuid,
    )
    return {
        "mediaId": media_uuid,
        "uploadUrl": signed.signed_url,
        "storagePath": signed.path,
        "expiresAt": expires_at.isoformat(),
    }


def submit_observation(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    client_uuid: str,
    payload: Mapping[str, object],
    media_uuids: Sequence[str],
    ai_provider: SpeciesSuggestionProvider | None,
    ai_rate_limiter: AiRateLimiter,
) -> tuple[dict[str, object], bool]:
    existing = db.get_by_uuid("observation", client_uuid, columns=_OBSERVATION_COLUMNS)
    if existing is not None:
        if existing.get("createdBy") != account_uuid:
            raise ObservationConflictError
        return _project_my_observations(db, storage, [existing])[0], False

    _prepare_media(
        db,
        storage,
        account_uuid=account_uuid,
        media_uuids=media_uuids,
        observation_uuid=None,
    )
    result = apply_audited_observation_action(
        db,
        operation="submit",
        actor=account_uuid,
        observation_uuid=client_uuid,
        payload=payload,
        media_uuids=media_uuids,
    )
    outcome = result["outcome"]
    if outcome == "conflict":
        raise ObservationConflictError
    if outcome in {"media_conflict", "invalid_media"}:
        raise ObservationMediaNotReadyError
    if outcome == "taxon_not_found":
        raise ValidationError("taxonId is not an active Taxon")
    if outcome not in {"created", "replayed"}:
        raise DatabaseError("Observation submission returned an invalid result")

    observation = _get_owned_observation(db, account_uuid, client_uuid)
    if outcome == "created":
        try:
            run_species_suggestion(
                db,
                storage,
                observation,
                provider=ai_provider,
                rate_limiter=ai_rate_limiter,
            )
        except (DatabaseError, StorageError):
            _LOG.warning("AI Analysis could not be saved for a submitted Observation")
        observation = _get_owned_observation(db, account_uuid, client_uuid)
    return _project_my_observations(db, storage, [observation])[0], outcome == "created"


def list_my_observations(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    args: Mapping[str, str],
) -> list[dict[str, object]]:
    limit, offset = parse_pagination(
        args,
        default_limit=DEFAULT_MY_OBSERVATIONS_LIMIT,
    )
    filters: list[QueryFilter] = [
        QueryFilter("createdBy", "eq", account_uuid),
        QueryFilter("archivedAt", "is", None),
    ]
    updated_since = args.get("updated_since")
    if updated_since:
        filters.append(
            QueryFilter("updatedAt", "gte", _parse_timestamp(updated_since, "updated_since"))
        )
    rows = db.list_page(
        "observation",
        filters=filters,
        columns=_OBSERVATION_COLUMNS,
        order_by=[("observedAt", True), ("uuid", True)],
        offset=offset,
        limit=limit,
    )
    return _project_my_observations(db, storage, rows)


def get_my_observation(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    observation_uuid: str,
) -> dict[str, object]:
    try:
        canonical_uuid = _canonical_uuid(observation_uuid, "uuid")
    except ValidationError as error:
        raise ObservationNotFoundError from error
    row = _get_owned_observation(db, account_uuid, canonical_uuid)
    return _project_my_observations(db, storage, [row])[0]


def update_my_observation(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    observation_uuid: str,
    payload: Mapping[str, object],
    media_uuids: Sequence[str] | None,
    ai_provider: SpeciesSuggestionProvider | None,
    ai_rate_limiter: AiRateLimiter,
) -> dict[str, object]:
    existing = _get_owned_observation(db, account_uuid, observation_uuid)
    if existing.get("status") != "needs_changes":
        raise ObservationInvalidStatusError
    if existing.get("taxonUuid") and payload.get(
        "taxon_uuid", existing.get("taxonUuid")
    ) is not None:
        if payload.get("claimed_common_name") or payload.get("claimed_scientific_name"):
            raise ValidationError("choose a Taxon or a Claimed Name, not both")
    if media_uuids is not None:
        _prepare_media(
            db,
            storage,
            account_uuid=account_uuid,
            media_uuids=media_uuids,
            observation_uuid=observation_uuid,
        )
    result = apply_audited_observation_action(
        db,
        operation="update",
        actor=account_uuid,
        observation_uuid=observation_uuid,
        payload=payload,
        media_uuids=media_uuids,
    )
    outcome = result["outcome"]
    if outcome == "not_found":
        raise ObservationNotFoundError
    if outcome == "invalid_status":
        raise ObservationInvalidStatusError
    if outcome in {"media_conflict", "invalid_media"}:
        raise ObservationMediaNotReadyError
    if outcome == "taxon_not_found":
        raise ValidationError("taxonId is not an active Taxon")
    if outcome != "updated":
        raise DatabaseError("Observation update returned an invalid result")

    removed_paths = result.get("removedStoragePaths")
    if isinstance(removed_paths, list) and removed_paths:
        try:
            storage.delete_objects([path for path in removed_paths if isinstance(path, str)])
        except StorageError:
            _LOG.warning("Archived Observation media could not be removed from Storage")

    updated = _get_owned_observation(db, account_uuid, observation_uuid)
    if any(key in payload for key in ("description", "habitat_notes", "behavior_notes")) or media_uuids is not None:
        try:
            run_species_suggestion(
                db,
                storage,
                updated,
                provider=ai_provider,
                rate_limiter=ai_rate_limiter,
            )
        except (DatabaseError, StorageError):
            _LOG.warning("AI Analysis could not be saved after an Observation update")
        updated = _get_owned_observation(db, account_uuid, observation_uuid)
    return _project_my_observations(db, storage, [updated])[0]


def withdraw_my_observation(
    db: Any,
    *,
    account_uuid: str,
    observation_uuid: str,
) -> dict[str, object]:
    try:
        canonical_uuid = _canonical_uuid(observation_uuid, "uuid")
    except ValidationError as error:
        raise ObservationNotFoundError from error
    result = apply_audited_observation_action(
        db,
        operation="withdraw",
        actor=account_uuid,
        observation_uuid=canonical_uuid,
        payload={},
        media_uuids=None,
    )
    outcome = result["outcome"]
    if outcome == "not_found":
        raise ObservationNotFoundError
    if outcome == "invalid_status":
        raise ObservationInvalidStatusError
    if outcome != "withdrawn":
        raise DatabaseError("Observation withdrawal returned an invalid result")
    return {"id": canonical_uuid, "status": "withdrawn"}


def _project_my_observations(
    db: Any,
    storage: Any,
    observations: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    if not observations:
        return []
    uuids = [str(row["uuid"]) for row in observations]
    taxon_uuids = sorted(
        {str(row["taxonUuid"]) for row in observations if row.get("taxonUuid")}
    )
    taxa_rows = (
        db.list_page(
            "taxon",
            filters=[QueryFilter("uuid", "in", taxon_uuids)],
            columns=("uuid", "commonName", "scientificName", "category", "isSensitiveDefault"),
            offset=0,
            limit=MAX_PAGE_SIZE,
        )
        if taxon_uuids
        else []
    )
    taxa_by_uuid = {str(row["uuid"]): project_taxon_summary(row) for row in taxa_rows}
    ai_rows = db.list_page(
        "ai_analysis",
        filters=[
            QueryFilter("observationUuid", "in", uuids),
            QueryFilter("analysisType", "eq", "species_suggestion"),
        ],
        columns=(
            "uuid",
            "observationUuid",
            "analysisType",
            "status",
            "provider",
            "model",
            "structuredResult",
            "updatedAt",
        ),
        order_by=[("updatedAt", True)],
        offset=0,
        limit=MAX_PAGE_SIZE,
    )
    ai_by_observation = {
        str(row["observationUuid"]): project_ai_analysis(row)
        for row in ai_rows
        if row.get("observationUuid")
    }

    review_reasons = _load_review_reasons(db, observations)
    media_by_observation = _load_media(db, uuids)
    signed_by_path: dict[str, str] = {}
    sign_items = [
        (str(media["storagePath"]), media["exifStrippedAt"])
        for media_rows in media_by_observation.values()
        for media in media_rows
        if isinstance(media.get("storagePath"), str)
    ]
    for start in range(0, len(sign_items), 100):
        signed_by_path.update(
            storage.create_signed_read_urls(sign_items[start : start + 100])
        )

    result: list[dict[str, object]] = []
    for observation in observations:
        observation_uuid = str(observation["uuid"])
        taxon_uuid = observation.get("taxonUuid")
        taxon = taxa_by_uuid.get(str(taxon_uuid)) if taxon_uuid else None
        latitude, longitude = _parse_point(observation.get("exactLocation"))
        media_rows = media_by_observation.get(observation_uuid, [])
        photo_urls = [
            signed_by_path[str(media["storagePath"])]
            for media in media_rows
            if str(media.get("storagePath")) in signed_by_path
        ]
        result.append(
            {
                "id": observation_uuid,
                "status": observation["status"],
                "taxon": taxon,
                "claimedName": observation.get("claimedCommonName"),
                "claimedScientificName": observation.get("claimedScientificName"),
                "wildlifeCategory": observation.get("wildlifeCategory"),
                "observedOn": _to_manila_date(observation.get("observedAt")),
                "observedAt": observation.get("observedAt"),
                "exactLocation": {"latitude": latitude, "longitude": longitude},
                "locationAccuracyM": observation.get("locationAccuracyM"),
                "isSensitive": bool(observation.get("isSensitive")),
                "isClaimed": bool(observation.get("claimedBy")),
                "fieldNotes": observation.get("description") or "",
                "description": observation.get("description"),
                "habitatNotes": observation.get("habitatNotes"),
                "behaviorNotes": observation.get("behaviorNotes"),
                "reviewReason": (
                    review_reasons.get(observation_uuid)
                    if observation.get("status") == "needs_changes"
                    else None
                ),
                "aiAnalysis": ai_by_observation.get(observation_uuid),
                "thumbnailUrl": photo_urls[0] if photo_urls else None,
                "photoUrls": photo_urls,
                "mediaIds": [str(media["uuid"]) for media in media_rows],
                "submittedAt": observation.get("submittedAt"),
                "statusChangedAt": observation.get("statusChangedAt"),
            }
        )
    return result


def _load_review_reasons(
    db: Any,
    observations: Sequence[Mapping[str, object]],
) -> dict[str, str | None]:
    needed = {
        str(row["uuid"])
        for row in observations
        if row.get("status") == "needs_changes"
    }
    reasons: dict[str, str | None] = {}
    if not needed:
        return reasons

    for page in range(10):
        rows = db.list_page(
            "review_event",
            filters=[
                QueryFilter("observationUuid", "in", sorted(needed)),
                QueryFilter("action", "eq", "request_changes"),
            ],
            columns=("observationUuid", "reason", "createdAt"),
            order_by=[("createdAt", True)],
            offset=page * MAX_PAGE_SIZE,
            limit=MAX_PAGE_SIZE,
        )
        for row in rows:
            observation_uuid = row.get("observationUuid")
            if isinstance(observation_uuid, str) and observation_uuid not in reasons:
                reason = row.get("reason")
                reasons[observation_uuid] = reason if isinstance(reason, str) else None
        if needed.issubset(reasons) or len(rows) < MAX_PAGE_SIZE:
            break
    return reasons


def _load_media(
    db: Any,
    observation_uuids: Sequence[str],
) -> dict[str, list[dict[str, object]]]:
    grouped: dict[str, list[dict[str, object]]] = {}
    for page in range(10):
        rows = db.list_page(
            "observation_media",
            filters=[
                QueryFilter("observationUuid", "in", observation_uuids),
                QueryFilter("archivedAt", "is", None),
                QueryFilter("exifStrippedAt", "is_not", None),
            ],
            columns=_MEDIA_COLUMNS,
            order_by=[("createdAt", False), ("uuid", False)],
            offset=page * MAX_PAGE_SIZE,
            limit=MAX_PAGE_SIZE,
        )
        for row in rows:
            if not isinstance(row.get("observationUuid"), str):
                continue
            grouped.setdefault(str(row["observationUuid"]), []).append(dict(row))
        if len(rows) < MAX_PAGE_SIZE:
            break
    for media_rows in grouped.values():
        media_rows.sort(
            key=lambda row: (str(row.get("createdAt") or ""), str(row.get("uuid") or ""))
        )
    return grouped


def _prepare_media(
    db: Any,
    storage: Any,
    *,
    account_uuid: str,
    media_uuids: Sequence[str],
    observation_uuid: str | None,
) -> None:
    if not media_uuids or len(media_uuids) > MAX_OBSERVATION_MEDIA or len(set(media_uuids)) != len(media_uuids):
        raise ObservationMediaNotReadyError
    rows = db.list_page(
        "observation_media",
        filters=[
            QueryFilter("uuid", "in", list(media_uuids)),
            QueryFilter("createdBy", "eq", account_uuid),
            QueryFilter("archivedAt", "is", None),
        ],
        columns=_MEDIA_COLUMNS,
        offset=0,
        limit=MAX_OBSERVATION_MEDIA,
    )
    if len(rows) != len(media_uuids):
        raise ObservationMediaNotReadyError
    rows_by_uuid = {str(row["uuid"]): row for row in rows}

    for media_uuid in media_uuids:
        row = rows_by_uuid.get(media_uuid)
        if row is None:
            raise ObservationMediaNotReadyError
        attached_to = row.get("observationUuid")
        if attached_to is not None and attached_to != observation_uuid:
            raise ObservationMediaNotReadyError
        if row.get("exifStrippedAt"):
            continue
        storage_path = row.get("storagePath")
        file_type = row.get("fileType")
        if not isinstance(storage_path, str) or not isinstance(file_type, str):
            raise DatabaseError("Observation media row is invalid")
        try:
            original = storage.download_object(storage_path)
        except StorageObjectNotFoundError as error:
            raise ObservationMediaNotReadyError from error
        try:
            sanitized = strip_image_metadata(original.content, content_type=file_type)
        except ValidationError as error:
            raise ObservationMediaNotReadyError from error
        storage.overwrite_object(storage_path, sanitized, content_type=file_type)
        media_filters: list[QueryFilter] = [
            QueryFilter("uuid", "eq", media_uuid),
            QueryFilter("createdBy", "eq", account_uuid),
            QueryFilter("archivedAt", "is", None),
        ]
        media_filters.append(
            QueryFilter("observationUuid", "is", None)
        )
        updated = db.update(
            "observation_media",
            {"exifStrippedAt": datetime.now(timezone.utc).isoformat()},
            filters=media_filters,
        )
        if not updated:
            raise ObservationMediaNotReadyError


def _get_owned_observation(db: Any, account_uuid: str, observation_uuid: str) -> dict[str, object]:
    row = db.get_one(
        "observation",
        filters=[
            QueryFilter("uuid", "eq", observation_uuid),
            QueryFilter("createdBy", "eq", account_uuid),
            QueryFilter("archivedAt", "is", None),
        ],
        columns=_OBSERVATION_COLUMNS,
    )
    if row is None:
        raise ObservationNotFoundError
    return row


def _parse_observation_fields(
    body: Mapping[str, object],
    *,
    partial: bool,
) -> tuple[dict[str, object], list[str] | None]:
    values: dict[str, object] = {}
    required = {"wildlifeCategory", "isSensitive", "exactLocation", "mediaIds"}
    if not partial:
        missing = required - body.keys()
        if missing:
            raise ValidationError("required Observation fields are missing")

    if "wildlifeCategory" in body:
        category = body["wildlifeCategory"]
        if not isinstance(category, str) or category not in WILDLIFE_CATEGORIES:
            raise ValidationError("invalid wildlifeCategory")
        values["wildlife_category"] = category

    if "isSensitive" in body:
        sensitivity = body["isSensitive"]
        if not isinstance(sensitivity, bool):
            raise ValidationError("isSensitive must be a boolean")
        values["is_sensitive"] = sensitivity

    if "taxonId" in body:
        taxon = body["taxonId"]
        values["taxon_uuid"] = _canonical_uuid(taxon, "taxonId") if taxon is not None else None
    elif not partial:
        values["taxon_uuid"] = None

    claimed_name_keys = {
        "claimedName": "claimed_common_name",
        "claimedScientificName": "claimed_scientific_name",
    }
    for request_key, db_key in claimed_name_keys.items():
        if request_key in body:
            value = body[request_key]
            if value is not None and not isinstance(value, str):
                raise ValidationError(f"{request_key} must be a string or null")
            values[db_key] = value.strip() if isinstance(value, str) and value.strip() else None
        elif not partial:
            values[db_key] = None

    if values.get("taxon_uuid") and (
        values.get("claimed_common_name") or values.get("claimed_scientific_name")
    ):
        raise ValidationError("choose a Taxon or a Claimed Name, not both")

    if "observedOn" in body and "observedAt" in body:
        raise ValidationError("send observedOn or observedAt, not both")
    if "observedOn" in body:
        raw_date = body["observedOn"]
        if not isinstance(raw_date, str) or _ISO_DATE.fullmatch(raw_date) is None:
            raise ValidationError("observedOn must be an ISO date")
        try:
            parsed_date = date.fromisoformat(raw_date)
        except ValueError as error:
            raise ValidationError("observedOn must be an ISO date") from error
        now_manila = _utc_now().astimezone(_MANILA_TZ)
        if parsed_date > now_manila.date():
            raise ValidationError("observedOn cannot be in the future")
        values["observed_at"] = datetime.combine(
            parsed_date,
            time.min,
            tzinfo=_MANILA_TZ,
        ).astimezone(timezone.utc).isoformat()
    elif "observedAt" in body:
        values["observed_at"] = _parse_observed_at(body["observedAt"])
    elif not partial:
        raise ValidationError("observedOn or observedAt is required")

    if "exactLocation" in body:
        values.update(_parse_exact_location(body["exactLocation"]))
    elif not partial:
        raise ValidationError("exactLocation is required")

    if "locationAccuracyM" in body:
        accuracy = body["locationAccuracyM"]
        if accuracy is None:
            values["location_accuracy_m"] = None
        elif isinstance(accuracy, bool) or not isinstance(accuracy, (int, float)) or accuracy < 0:
            raise ValidationError("locationAccuracyM must be a non-negative number or null")
        elif not math.isfinite(float(accuracy)):
            raise ValidationError("locationAccuracyM must be finite")
        else:
            values["location_accuracy_m"] = float(accuracy)
    elif not partial:
        values["location_accuracy_m"] = None

    for request_key, db_key in (
        ("fieldNotes", "description"),
        ("description", "description"),
        ("habitatNotes", "habitat_notes"),
        ("behaviorNotes", "behavior_notes"),
    ):
        if request_key not in body:
            continue
        value = body[request_key]
        if value is not None and not isinstance(value, str):
            raise ValidationError(f"{request_key} must be a string or null")
        clean_value = value.strip() if isinstance(value, str) else None
        if db_key == "description" and db_key in values and values[db_key] != clean_value:
            raise ValidationError("fieldNotes and description cannot disagree")
        values[db_key] = clean_value
    if not partial:
        values.setdefault("description", None)
        values.setdefault("habitat_notes", None)
        values.setdefault("behavior_notes", None)

    media_ids: list[str] | None = None
    if "mediaIds" in body:
        raw_ids = body["mediaIds"]
        if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= MAX_OBSERVATION_MEDIA:
            raise ValidationError("mediaIds must contain between 1 and 5 media UUIDs")
        media_ids = [_canonical_uuid(item, "mediaIds") for item in raw_ids]
        if len(set(media_ids)) != len(media_ids):
            raise ValidationError("mediaIds must not contain duplicates")
    elif not partial:
        raise ValidationError("mediaIds are required")
    return values, media_ids


def _parse_exact_location(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != {"latitude", "longitude"}:
        raise ValidationError("exactLocation must contain latitude and longitude")
    latitude = value["latitude"]
    longitude = value["longitude"]
    if (
        isinstance(latitude, bool)
        or not isinstance(latitude, (int, float))
        or not math.isfinite(float(latitude))
        or not -90 <= latitude <= 90
        or isinstance(longitude, bool)
        or not isinstance(longitude, (int, float))
        or not math.isfinite(float(longitude))
        or not -180 <= longitude <= 180
    ):
        raise ValidationError("exactLocation coordinates are out of range")
    return {"latitude": float(latitude), "longitude": float(longitude)}


def _parse_observed_at(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("observedAt must be an ISO timestamp")
    try:
        timestamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise ValidationError("observedAt must be an ISO timestamp") from error
    if timestamp.tzinfo is None:
        raise ValidationError("observedAt must include a timezone")
    timestamp = timestamp.astimezone(timezone.utc)
    if timestamp > _utc_now():
        raise ValidationError("observedAt cannot be in the future")
    return timestamp.isoformat()


def _parse_timestamp(value: str, name: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise ValidationError(f"{name} must be an ISO timestamp") from error
    if parsed.tzinfo is None:
        raise ValidationError(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def _request_object(
    payload: object,
    allowed: set[str],
    required: set[str],
) -> Mapping[str, object]:
    if not isinstance(payload, Mapping):
        raise ValidationError("request body must be a JSON object")
    if set(payload) - allowed:
        raise ValidationError("request body contains unsupported fields")
    if required - payload.keys():
        raise ValidationError("required request fields are missing")
    return payload


def _canonical_uuid(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a UUID")
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise ValidationError(f"{name} must be a UUID") from error
    if str(parsed) != value.lower():
        raise ValidationError(f"{name} must be a canonical UUID")
    return str(parsed)


def _utc_now(value: datetime | None = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = [
    "DEFAULT_MY_OBSERVATIONS_LIMIT",
    "MAX_OBSERVATION_MEDIA",
    "ObservationConflictError",
    "ObservationInvalidStatusError",
    "ObservationMediaNotReadyError",
    "ObservationNotFoundError",
    "create_upload",
    "get_my_observation",
    "list_my_observations",
    "parse_create_observation_request",
    "parse_update_observation_request",
    "parse_upload_request",
    "submit_observation",
    "update_my_observation",
    "withdraw_my_observation",
]
