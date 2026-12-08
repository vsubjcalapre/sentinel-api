from __future__ import annotations

import hmac
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from sentinel_api.audit import AuditAction, AuditEntityType, record_audit_event
from sentinel_api.auth import InvalidBearerToken, extract_bearer_token
from sentinel_api.config import Settings
from sentinel_api.storage import (
    MAX_DELETE_BATCH_SIZE,
    validate_storage_path,
)

_LOGGER = logging.getLogger(__name__)


class CronSecretNotConfiguredError(Exception):
    """Raised when CRON_SECRET is not configured on the server."""


class RetentionPurgeDatabase(Protocol):
    def run_retention_purge(self) -> list[str]: ...

    def insert(self, table: str, row: Mapping[str, object]) -> dict[str, object]: ...


class RetentionPurgeStorage(Protocol):
    def delete_objects(self, paths: Sequence[str]) -> list[str]: ...


@dataclass(frozen=True)
class RetentionPurgeSummary:
    storage_paths_requested: int
    storage_objects_deleted: int
    storage_objects_missing: int
    storage_objects_failed: int

    def to_dict(self) -> dict[str, int]:
        return {
            "storagePathsRequested": self.storage_paths_requested,
            "storageObjectsDeleted": self.storage_objects_deleted,
            "storageObjectsMissing": self.storage_objects_missing,
            "storageObjectsFailed": self.storage_objects_failed,
        }


def verify_cron_authorization(
    authorization: str | None,
    settings: Settings,
) -> None:
    try:
        cron_config = settings.require_cron()
    except ValueError as error:
        raise CronSecretNotConfiguredError("CRON_SECRET is not configured") from error

    token = extract_bearer_token(authorization)
    if not hmac.compare_digest(
        token.encode("utf-8"),
        cron_config.secret.encode("utf-8"),
    ):
        raise InvalidBearerToken


def execute_retention_purge(
    db: RetentionPurgeDatabase,
    storage: RetentionPurgeStorage,
) -> RetentionPurgeSummary:
    raw_paths = db.run_retention_purge()
    unique_paths = list(dict.fromkeys(raw_paths))

    valid_paths: list[str] = []
    malformed_count = 0
    for path in unique_paths:
        try:
            valid_paths.append(validate_storage_path(path))
        except ValueError:
            malformed_count += 1

    if malformed_count > 0:
        _LOGGER.warning(
            "Retention Purge skipped %d malformed storage path(s)",
            malformed_count,
        )

    deleted_count = 0
    missing_count = 0
    failed_count = malformed_count

    for start in range(0, len(valid_paths), MAX_DELETE_BATCH_SIZE):
        batch = valid_paths[start : start + MAX_DELETE_BATCH_SIZE]
        try:
            deleted = storage.delete_objects(batch)
        except Exception:
            failed_count += len(batch)
            _LOGGER.warning(
                "Retention Purge storage batch deletion failed for %d object(s)",
                len(batch),
            )
            continue
        deleted_in_batch = len(set(batch).intersection(deleted))
        deleted_count += deleted_in_batch
        missing_count += len(batch) - deleted_in_batch

    try:
        record_audit_event(
            db,
            actor=None,
            action=AuditAction.RETENTION_PURGE_EXECUTED,
            entity_type=AuditEntityType.RETENTION_PURGE,
            entity_uuid=None,
        )
    except Exception:
        _LOGGER.warning("Retention Purge failed to record Audit Log entry")

    summary = RetentionPurgeSummary(
        storage_paths_requested=len(unique_paths),
        storage_objects_deleted=deleted_count,
        storage_objects_missing=missing_count,
        storage_objects_failed=failed_count,
    )
    _LOGGER.info(
        "Retention Purge finished: storagePathsRequested=%d "
        "storageObjectsDeleted=%d storageObjectsMissing=%d storageObjectsFailed=%d",
        summary.storage_paths_requested,
        summary.storage_objects_deleted,
        summary.storage_objects_missing,
        summary.storage_objects_failed,
    )
    return summary


__all__ = [
    "CronSecretNotConfiguredError",
    "RetentionPurgeDatabase",
    "RetentionPurgeStorage",
    "RetentionPurgeSummary",
    "execute_retention_purge",
    "verify_cron_authorization",
]
