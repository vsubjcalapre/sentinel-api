from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import Protocol
from uuid import UUID


class AuditEntityType(str, Enum):
    PROFILE = "profile"
    OBSERVATION = "observation"
    OBSERVATION_MEDIA = "observation_media"
    REPORT = "report"
    RETENTION_PURGE = "retention_purge"


class AuditAction(str, Enum):
    PROFILE_UPDATED = "profile.updated"
    CONSENT_RECORDED = "consent.recorded"
    UPLOAD_URL_ISSUED = "upload.url_issued"
    MEDIA_EXIF_STRIPPED = "media.exif_stripped"
    OBSERVATION_SUBMITTED = "observation.submitted"
    OBSERVATION_UPDATED = "observation.updated"
    OBSERVATION_WITHDRAWN = "observation.withdrawn"
    AI_ANALYSIS_RETRIED = "ai_analysis.retried"
    OBSERVATION_CLAIMED = "observation.claimed"
    OBSERVATION_UNCLAIMED = "observation.unclaimed"
    OBSERVATION_APPROVED = "observation.approved"
    OBSERVATION_CHANGES_REQUESTED = "observation.changes_requested"
    OBSERVATION_REJECTED = "observation.rejected"
    OBSERVATION_SENSITIVITY_FLAGGED = "observation.sensitivity_flagged"
    OBSERVATION_SENSITIVITY_UNFLAGGED = "observation.sensitivity_unflagged"
    REPORT_VIEWED = "report.viewed"
    REPORT_EXPORTED = "report.exported"
    RETENTION_PURGE_EXECUTED = "retention_purge.executed"


_SYSTEM_ACTIONS: frozenset[AuditAction] = frozenset(
    {
        AuditAction.RETENTION_PURGE_EXECUTED,
    }
)

_ENTITY_OPTIONAL_ACTIONS: frozenset[AuditAction] = frozenset(
    {
        AuditAction.REPORT_VIEWED,
        AuditAction.REPORT_EXPORTED,
        AuditAction.RETENTION_PURGE_EXECUTED,
    }
)


class AuditDatabase(Protocol):
    def insert(
        self,
        table: str,
        row: Mapping[str, object],
    ) -> dict[str, object]: ...

class ObservationActionDatabase(Protocol):
    def apply_contributor_observation_action(
        self,
        *,
        operation: str,
        actor: str,
        observation_uuid: str,
        payload: Mapping[str, object],
        media_uuids: Sequence[str] | None,
    ) -> dict[str, object]: ...


class ReviewActionDatabase(Protocol):
    def apply_review_action(
        self,
        *,
        operation: str,
        actor: str,
        observation_uuid: str,
        payload: Mapping[str, object],
    ) -> dict[str, object]: ...


# Audit Log actions each Reviewer operation may write. The database function
# writes the entry; set_sensitivity writes flagged or unflagged depending on
# the resulting sensitivity.
REVIEW_OPERATION_AUDIT_ACTIONS: Mapping[str, frozenset[AuditAction]] = MappingProxyType(
    {
        "claim": frozenset({AuditAction.OBSERVATION_CLAIMED}),
        "unclaim": frozenset({AuditAction.OBSERVATION_UNCLAIMED}),
        "approve": frozenset({AuditAction.OBSERVATION_APPROVED}),
        "request_changes": frozenset({AuditAction.OBSERVATION_CHANGES_REQUESTED}),
        "reject": frozenset({AuditAction.OBSERVATION_REJECTED}),
        "set_sensitivity": frozenset(
            {
                AuditAction.OBSERVATION_SENSITIVITY_FLAGGED,
                AuditAction.OBSERVATION_SENSITIVITY_UNFLAGGED,
            }
        ),
    }
)


_OBSERVATION_ACTIONS: Mapping[str, AuditAction] = {
    "submit": AuditAction.OBSERVATION_SUBMITTED,
    "update": AuditAction.OBSERVATION_UPDATED,
    "withdraw": AuditAction.OBSERVATION_WITHDRAWN,
}


def _validate_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a canonical UUID string")
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise ValueError(f"{field_name} must be a canonical UUID string") from error
    if str(parsed) != value.lower():
        raise ValueError(f"{field_name} must be a canonical UUID string")
    return str(parsed)


def _validate_optional_uuid(
    value: object,
    field_name: str,
    *,
    action: AuditAction,
    nullable_actions: frozenset[AuditAction],
) -> str | None:
    if value is None:
        if action not in nullable_actions:
            raise ValueError(f"{field_name} is required for {action.value}")
        return None
    return _validate_uuid(value, field_name)


def record_audit_event(
    db: AuditDatabase,
    *,
    actor: str | None,
    action: AuditAction,
    entity_type: AuditEntityType,
    entity_uuid: str | None = None,
) -> dict[str, object]:
    """Write an immutable Audit Log entry with identifiers only (never Observation content)."""
    if not isinstance(action, AuditAction):
        raise TypeError("action must be an AuditAction enum member")
    if not isinstance(entity_type, AuditEntityType):
        raise TypeError("entity_type must be an AuditEntityType enum member")

    normalized_actor = _validate_optional_uuid(
        actor,
        "actor",
        action=action,
        nullable_actions=_SYSTEM_ACTIONS,
    )
    normalized_entity_uuid = _validate_optional_uuid(
        entity_uuid,
        "entity_uuid",
        action=action,
        nullable_actions=_ENTITY_OPTIONAL_ACTIONS,
    )

    payload: dict[str, object] = {
        "action": action.value,
        "entityType": entity_type.value,
        "entityUuid": normalized_entity_uuid,
        "createdBy": normalized_actor,
    }
    return db.insert("audit_log", payload)


def apply_audited_observation_action(
    db: ObservationActionDatabase,
    *,
    operation: str,
    actor: str,
    observation_uuid: str,
    payload: Mapping[str, object],
    media_uuids: Sequence[str] | None,
) -> dict[str, object]:
    """Apply a lifecycle transition with its identifier-only Audit Log entry."""
    action = _OBSERVATION_ACTIONS.get(operation)
    if action is None:
        raise ValueError("unsupported observation audit action")
    normalized_actor = _validate_uuid(actor, "actor")
    normalized_observation = _validate_uuid(observation_uuid, "entity_uuid")
    return db.apply_contributor_observation_action(
        operation=operation,
        actor=normalized_actor,
        observation_uuid=normalized_observation,
        payload=payload,
        media_uuids=media_uuids,
    )


def apply_audited_review_action(
    db: ReviewActionDatabase,
    *,
    operation: str,
    actor: str,
    observation_uuid: str,
    payload: Mapping[str, object],
) -> dict[str, object]:
    """Apply a Reviewer action with its identifier-only Audit Log entry."""
    if operation not in REVIEW_OPERATION_AUDIT_ACTIONS:
        raise ValueError("unsupported review audit action")
    return db.apply_review_action(
        operation=operation,
        actor=_validate_uuid(actor, "actor"),
        observation_uuid=_validate_uuid(observation_uuid, "entity_uuid"),
        payload=payload,
    )


__all__ = [
    "REVIEW_OPERATION_AUDIT_ACTIONS",
    "AuditAction",
    "AuditDatabase",
    "AuditEntityType",
    "ObservationActionDatabase",
    "ReviewActionDatabase",
    "apply_audited_observation_action",
    "apply_audited_review_action",
    "record_audit_event",
]
