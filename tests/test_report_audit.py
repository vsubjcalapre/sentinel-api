from __future__ import annotations

from datetime import date

import pytest
from flask import Flask

from sentinel_api.audit import AuditAction
from sentinel_api.auth import AuthenticatedUser, UserRole
from sentinel_api.report_audit import record_report_access

ACTOR_UUID = "11111111-1111-4111-8111-111111111111"


class FakeDatabase:
    def __init__(self) -> None:
        self.inserted: list[tuple[str, dict[str, object]]] = []

    def insert(self, table: str, row: dict[str, object]) -> dict[str, object]:
        self.inserted.append((table, dict(row)))
        return dict(row)


@pytest.fixture
def audit_context():
    app = Flask(__name__)
    db = FakeDatabase()
    app.config["DATABASE"] = db
    actor = AuthenticatedUser(
        account_uuid=ACTOR_UUID,
        role=UserRole.ADMINISTRATOR,
        display_name="Administrator",
        public_attribution_enabled=True,
        consent_notice_uuid=None,
        consent_given_at=None,
        license_accepted_at=None,
        access_token="not-a-real-token",
    )
    return app, db, actor


@pytest.mark.parametrize(
    ("report_format", "expected_action"),
    [
        ("json", AuditAction.REPORT_VIEWED.value),
        ("csv", AuditAction.REPORT_EXPORTED.value),
    ],
)
def test_record_report_access_uses_identifier_only_audit_helper(
    audit_context, report_format, expected_action
):
    app, db, actor = audit_context

    with app.app_context():
        record_report_access(
            actor,
            date(2026, 1, 1),
            date(2026, 1, 31),
            report_format,
        )

    assert db.inserted == [
        (
            "audit_log",
            {
                "action": expected_action,
                "entityType": "report",
                "entityUuid": None,
                "createdBy": ACTOR_UUID,
            },
        )
    ]


def test_record_report_access_rejects_unknown_format_without_logging(audit_context):
    app, db, actor = audit_context

    with app.app_context(), pytest.raises(ValueError, match="format"):
        record_report_access(actor, date(2026, 1, 1), date(2026, 1, 31), "xml")  # type: ignore[arg-type]

    assert db.inserted == []


def test_record_report_access_requires_the_request_database():
    app = Flask(__name__)
    actor = AuthenticatedUser(
        account_uuid=ACTOR_UUID,
        role=UserRole.ADMINISTRATOR,
        display_name="Administrator",
        public_attribution_enabled=True,
        consent_notice_uuid=None,
        consent_given_at=None,
        license_accepted_at=None,
        access_token="not-a-real-token",
    )

    with app.app_context(), pytest.raises(RuntimeError, match="configured request database"):
        record_report_access(actor, date(2026, 1, 1), date(2026, 1, 31), "json")
