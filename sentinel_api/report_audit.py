from __future__ import annotations

from datetime import date
from typing import Literal

from flask import current_app

from sentinel_api.auth import AuthenticatedUser
from sentinel_api.audit import AuditAction, AuditEntityType, record_audit_event


def record_report_access(
    actor: AuthenticatedUser,
    date_from: date,
    date_to: date,
    format: Literal["json", "csv"],
) -> None:
    """Record report access using the identifier-only Audit Log schema.

    The current audit schema has no metadata columns, so the date range and
    format remain accepted for the handler contract but are not persisted.
    Report contents and breakdowns are never written to the Audit Log.
    """
    if format not in ("json", "csv"):
        raise ValueError("format must be json or csv")

    db = current_app.config.get("DATABASE")
    if db is None:
        raise RuntimeError("report auditing requires the configured request database")

    record_audit_event(
        db,
        actor=actor.account_uuid,
        action=(
            AuditAction.REPORT_EXPORTED
            if format == "csv"
            else AuditAction.REPORT_VIEWED
        ),
        entity_type=AuditEntityType.REPORT,
        entity_uuid=None,
    )
