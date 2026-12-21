from __future__ import annotations

from datetime import date
from typing import Literal

from flask import current_app, has_app_context

from sentinel_api.audit import (
    AuditAction,
    AuditDatabase,
    AuditEntityType,
    record_audit_event,
)
from sentinel_api.auth import AuthenticatedUser
from sentinel_api.database import SupabaseDatabase


def _resolve_database(db: AuditDatabase | None) -> AuditDatabase:
    if db is not None:
        return db
    if has_app_context():
        configured = current_app.config.get("DATABASE")
        if configured is not None:
            return configured
        database = SupabaseDatabase(settings=current_app.config.get("SETTINGS"))
        current_app.config["DATABASE"] = database
        return database
    return SupabaseDatabase()


def record_report_access(
    actor: AuthenticatedUser,
    date_from: date,
    date_to: date,
    format: Literal["json", "csv"],
    *,
    db: AuditDatabase | None = None,
) -> dict[str, object]:
    """Write an identifier-only Audit Log entry for a report view or CSV export."""
    if format == "csv":
        action = AuditAction.REPORT_EXPORTED
    elif format == "json":
        action = AuditAction.REPORT_VIEWED
    else:
        raise ValueError(f"unsupported report format: {format!r}")

    return record_audit_event(
        _resolve_database(db),
        actor=actor.account_uuid,
        action=action,
        entity_type=AuditEntityType.REPORT,
        entity_uuid=None,
    )
