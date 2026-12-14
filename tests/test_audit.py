from __future__ import annotations

import pytest

from sentinel_api.audit import (
    REVIEW_OPERATION_AUDIT_ACTIONS,
    AuditAction,
    AuditEntityType,
    apply_audited_review_action,
    record_audit_event,
)
from sentinel_api.database import DatabaseError

ACTOR_UUID = "11111111-1111-4111-8111-111111111111"
ENTITY_UUID = "22222222-2222-4222-8222-222222222222"


class FakeDatabase:
    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.inserted: list[tuple[str, dict[str, object]]] = []
        self._fail_with = fail_with

    def insert(self, table: str, row: dict[str, object]) -> dict[str, object]:
        if self._fail_with is not None:
            raise self._fail_with
        self.inserted.append((table, dict(row)))
        return {
            "uuid": "33333333-3333-4333-8333-333333333333",
            **row,
            "createdAt": "2026-12-07T14:00:00+00:00",
        }


def test_record_audit_event_writes_only_identifiers_and_enums():
    db = FakeDatabase()

    created = record_audit_event(
        db,
        actor=ACTOR_UUID,
        action=AuditAction.OBSERVATION_SUBMITTED,
        entity_type=AuditEntityType.OBSERVATION,
        entity_uuid=ENTITY_UUID,
    )

    assert len(db.inserted) == 1
    table, payload = db.inserted[0]
    assert table == "audit_log"
    assert set(payload.keys()) == {"action", "entityType", "entityUuid", "createdBy"}
    assert payload == {
        "action": "observation.submitted",
        "entityType": "observation",
        "entityUuid": ENTITY_UUID,
        "createdBy": ACTOR_UUID,
    }
    assert created["action"] == "observation.submitted"


def test_record_audit_event_allows_null_actor_and_entity_only_for_system_actions():
    db = FakeDatabase()

    record_audit_event(
        db,
        actor=None,
        action=AuditAction.RETENTION_PURGE_EXECUTED,
        entity_type=AuditEntityType.RETENTION_PURGE,
        entity_uuid=None,
    )

    assert db.inserted == [
        (
            "audit_log",
            {
                "action": "retention_purge.executed",
                "entityType": "retention_purge",
                "entityUuid": None,
                "createdBy": None,
            },
        )
    ]


def test_record_audit_event_allows_null_entity_uuid_for_report_actions():
    db = FakeDatabase()

    record_audit_event(
        db,
        actor=ACTOR_UUID,
        action=AuditAction.REPORT_EXPORTED,
        entity_type=AuditEntityType.REPORT,
        entity_uuid=None,
    )

    assert db.inserted[0][1] == {
        "action": "report.exported",
        "entityType": "report",
        "entityUuid": None,
        "createdBy": ACTOR_UUID,
    }


def test_record_audit_event_rejects_null_actor_for_human_action():
    db = FakeDatabase()

    with pytest.raises(ValueError, match="actor"):
        record_audit_event(
            db,
            actor=None,
            action=AuditAction.OBSERVATION_APPROVED,
            entity_type=AuditEntityType.OBSERVATION,
            entity_uuid=ENTITY_UUID,
        )

    assert db.inserted == []


def test_record_audit_event_rejects_null_entity_uuid_for_entity_scoped_action():
    db = FakeDatabase()

    with pytest.raises(ValueError, match="entity_uuid"):
        record_audit_event(
            db,
            actor=ACTOR_UUID,
            action=AuditAction.OBSERVATION_CLAIMED,
            entity_type=AuditEntityType.OBSERVATION,
            entity_uuid=None,
        )

    assert db.inserted == []


@pytest.mark.parametrize(
    "bad_action",
    [
        "observation.submitted",
        "Philippine Eagle spotted near Lake Danao",
        "",
    ],
)
def test_record_audit_event_rejects_non_enum_action_strings(bad_action: str):
    db = FakeDatabase()

    with pytest.raises(TypeError, match="AuditAction"):
        record_audit_event(
            db,
            actor=ACTOR_UUID,
            action=bad_action,  # type: ignore[arg-type]
            entity_type=AuditEntityType.OBSERVATION,
            entity_uuid=ENTITY_UUID,
        )

    assert db.inserted == []


def test_record_audit_event_rejects_non_enum_entity_type():
    db = FakeDatabase()

    with pytest.raises(TypeError, match="AuditEntityType"):
        record_audit_event(
            db,
            actor=ACTOR_UUID,
            action=AuditAction.OBSERVATION_SUBMITTED,
            entity_type="observation",  # type: ignore[arg-type]
            entity_uuid=ENTITY_UUID,
        )

    assert db.inserted == []


@pytest.mark.parametrize(
    "bad_uuid",
    [
        "user@example.com",
        "Juan Dela Cruz",
        "10.6765, 124.8006",
        "",
        "not-a-uuid",
    ],
)
def test_record_audit_event_rejects_non_uuid_pii_in_actor_or_entity_uuid(bad_uuid: str):
    db = FakeDatabase()

    with pytest.raises(ValueError, match="actor"):
        record_audit_event(
            db,
            actor=bad_uuid,
            action=AuditAction.PROFILE_UPDATED,
            entity_type=AuditEntityType.PROFILE,
            entity_uuid=ENTITY_UUID,
        )

    with pytest.raises(ValueError, match="entity_uuid"):
        record_audit_event(
            db,
            actor=ACTOR_UUID,
            action=AuditAction.PROFILE_UPDATED,
            entity_type=AuditEntityType.PROFILE,
            entity_uuid=bad_uuid,
        )

    assert db.inserted == []


def test_record_audit_event_fails_closed_when_database_insert_fails():
    db = FakeDatabase(fail_with=DatabaseError("Supabase request failed"))

    with pytest.raises(DatabaseError):
        record_audit_event(
            db,
            actor=ACTOR_UUID,
            action=AuditAction.CONSENT_RECORDED,
            entity_type=AuditEntityType.PROFILE,
            entity_uuid=ACTOR_UUID,
        )


# ---- apply_audited_review_action --------------------------------------------


class FakeReviewDatabase:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def apply_review_action(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        return {"outcome": "claimed", "replayed": False, "status": "under_review"}


def test_review_operations_match_the_database_function_and_audit_enum():
    # Operations accepted by apply_review_action in migration v1.0.2.sql.
    assert set(REVIEW_OPERATION_AUDIT_ACTIONS) == {
        "claim",
        "unclaim",
        "approve",
        "request_changes",
        "reject",
        "set_sensitivity",
    }
    written = set().union(*REVIEW_OPERATION_AUDIT_ACTIONS.values())
    assert written == {
        AuditAction.OBSERVATION_CLAIMED,
        AuditAction.OBSERVATION_UNCLAIMED,
        AuditAction.OBSERVATION_APPROVED,
        AuditAction.OBSERVATION_CHANGES_REQUESTED,
        AuditAction.OBSERVATION_REJECTED,
        AuditAction.OBSERVATION_SENSITIVITY_FLAGGED,
        AuditAction.OBSERVATION_SENSITIVITY_UNFLAGGED,
    }
    # The SQL function writes these exact strings.
    assert {action.value for action in written} == {
        "observation.claimed",
        "observation.unclaimed",
        "observation.approved",
        "observation.changes_requested",
        "observation.rejected",
        "observation.sensitivity_flagged",
        "observation.sensitivity_unflagged",
    }


def test_apply_audited_review_action_passes_canonical_uuids_and_payload():
    db = FakeReviewDatabase()

    result = apply_audited_review_action(
        db,
        operation="request_changes",
        actor=ACTOR_UUID.upper(),
        observation_uuid=ENTITY_UUID,
        payload={"reason": "Add a clearer photo."},
    )

    assert result["outcome"] == "claimed"
    assert db.calls == [
        {
            "operation": "request_changes",
            "actor": ACTOR_UUID,
            "observation_uuid": ENTITY_UUID,
            "payload": {"reason": "Add a clearer photo."},
        }
    ]


@pytest.mark.parametrize("operation", ["delete", "submit", "withdraw", "", "CLAIM"])
def test_apply_audited_review_action_rejects_unknown_operations(operation):
    db = FakeReviewDatabase()

    with pytest.raises(ValueError):
        apply_audited_review_action(
            db, operation=operation, actor=ACTOR_UUID, observation_uuid=ENTITY_UUID, payload={}
        )

    assert db.calls == []


@pytest.mark.parametrize(
    ("actor", "observation_uuid"),
    [
        ("reviewer@example.com", ENTITY_UUID),
        (ACTOR_UUID, "not-a-uuid"),
        (ACTOR_UUID.replace("-", ""), ENTITY_UUID),
        (None, ENTITY_UUID),
    ],
)
def test_apply_audited_review_action_rejects_non_uuid_identifiers(actor, observation_uuid):
    db = FakeReviewDatabase()

    with pytest.raises(ValueError):
        apply_audited_review_action(
            db, operation="claim", actor=actor, observation_uuid=observation_uuid, payload={}
        )

    assert db.calls == []
