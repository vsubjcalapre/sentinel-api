from __future__ import annotations

import json
import logging
from pathlib import Path

from app import create_app
from sentinel_api.audit import AuditAction, AuditEntityType
from sentinel_api.config import Settings
from sentinel_api.database import DatabaseError
from sentinel_api.operation_codes import OperationCode
from sentinel_api.retention_purge import execute_retention_purge
from sentinel_api.storage import MAX_DELETE_BATCH_SIZE, StorageError


class FakeRetentionDatabase:
    def __init__(
        self,
        paths: list[str] | None = None,
        *,
        purge_error: Exception | None = None,
        audit_error: Exception | None = None,
    ) -> None:
        self.paths = list(paths or [])
        self.purge_error = purge_error
        self.audit_error = audit_error
        self.purge_calls = 0
        self.inserted_audit_rows: list[tuple[str, dict[str, object]]] = []

    def run_retention_purge(self) -> list[str]:
        self.purge_calls += 1
        if self.purge_error is not None:
            raise self.purge_error
        return list(self.paths)

    def insert(self, table: str, row: dict[str, object]) -> dict[str, object]:
        if self.audit_error is not None:
            raise self.audit_error
        self.inserted_audit_rows.append((table, dict(row)))
        return dict(row)


class FakeRetentionStorage:
    def __init__(self, handler=None) -> None:
        self.deleted_batches: list[list[str]] = []
        self._handler = handler

    def delete_objects(self, paths: list[str]) -> list[str]:
        batch = list(paths)
        self.deleted_batches.append(batch)
        if self._handler is not None:
            return self._handler(len(self.deleted_batches), batch)
        return batch


def test_retention_purge_returns_503_when_cron_secret_is_unconfigured():
    db = FakeRetentionDatabase(paths=["obs/a.jpg"])
    storage = FakeRetentionStorage()
    app = create_app(
        Settings.from_environment({}),
        db=db,
        storage=storage,
    )
    client = app.test_client()

    for method in ("get", "post"):
        response = getattr(client, method)(
            "/v1/internal/retention-purge",
            headers={"Authorization": "Bearer any-token"},
        )
        assert response.status_code == 503
        assert response.get_json() == {
            "data": None,
            "feedback": {
                "opCode": OperationCode.SERVICE_UNAVAILABLE.value,
                "message": "The service is temporarily unavailable.",
            },
        }

    assert db.purge_calls == 0
    assert storage.deleted_batches == []


def test_retention_purge_rejects_missing_malformed_and_invalid_bearer_tokens():
    db = FakeRetentionDatabase(paths=["obs/a.jpg"])
    storage = FakeRetentionStorage()
    app = create_app(
        Settings(cron_secret="top-secret-cron-value"),
        db=db,
        storage=storage,
    )
    client = app.test_client()

    invalid_headers = [
        {},
        {"Authorization": ""},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer wrong-secret"},
        {"Authorization": "Bearer top-secret-cron-value extra"},
    ]

    for method in ("get", "post"):
        for headers in invalid_headers:
            response = getattr(client, method)(
                "/v1/internal/retention-purge",
                headers=headers,
            )
            assert response.status_code == 401
            assert response.get_json() == {
                "data": None,
                "feedback": {
                    "opCode": OperationCode.AUTH_REQUIRED.value,
                    "message": "Authentication is required.",
                },
            }

    assert db.purge_calls == 0
    assert storage.deleted_batches == []


def test_retention_purge_accepts_get_and_post_with_empty_paths_and_records_audit():
    db = FakeRetentionDatabase(paths=[])
    storage = FakeRetentionStorage()
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db,
        storage=storage,
    )
    client = app.test_client()

    for method in ("get", "post"):
        response = getattr(client, method)(
            "/v1/internal/retention-purge",
            headers={"Authorization": "Bearer cron-secret-123"},
        )
        assert response.status_code == 200
        assert response.get_json() == {
            "data": {
                "storagePathsRequested": 0,
                "storageObjectsDeleted": 0,
                "storageObjectsMissing": 0,
                "storageObjectsFailed": 0,
            },
            "feedback": {
                "opCode": OperationCode.RETENTION_PURGE_COMPLETED.value,
                "message": "Retention Purge completed.",
            },
        }

    assert db.purge_calls == 2
    assert storage.deleted_batches == []
    assert db.inserted_audit_rows == [
        (
            "audit_log",
            {
                "action": AuditAction.RETENTION_PURGE_EXECUTED.value,
                "entityType": AuditEntityType.RETENTION_PURGE.value,
                "entityUuid": None,
                "createdBy": None,
            },
        ),
        (
            "audit_log",
            {
                "action": AuditAction.RETENTION_PURGE_EXECUTED.value,
                "entityType": AuditEntityType.RETENTION_PURGE.value,
                "entityUuid": None,
                "createdBy": None,
            },
        ),
    ]


def test_retention_purge_deduplicates_paths_preserving_order():
    db = FakeRetentionDatabase(paths=["obs/b.jpg", "obs/a.jpg", "obs/b.jpg"])
    storage = FakeRetentionStorage()
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db,
        storage=storage,
    )

    response = app.test_client().post(
        "/v1/internal/retention-purge",
        headers={"Authorization": "Bearer cron-secret-123"},
    )

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "storagePathsRequested": 2,
        "storageObjectsDeleted": 2,
        "storageObjectsMissing": 0,
        "storageObjectsFailed": 0,
    }
    assert storage.deleted_batches == [["obs/b.jpg", "obs/a.jpg"]]


def test_retention_purge_returns_503_database_unavailable_when_rpc_fails():
    db = FakeRetentionDatabase(purge_error=DatabaseError("rpc failed"))
    storage = FakeRetentionStorage()
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db,
        storage=storage,
    )

    response = app.test_client().get(
        "/v1/internal/retention-purge",
        headers={"Authorization": "Bearer cron-secret-123"},
    )

    assert response.status_code == 503
    assert response.get_json() == {
        "data": None,
        "feedback": {
            "opCode": OperationCode.DATABASE_UNAVAILABLE.value,
            "message": "The database is temporarily unavailable.",
        },
    }
    assert storage.deleted_batches == []
    assert db.inserted_audit_rows == []


def test_retention_purge_chunks_over_100_paths_and_counts_missing_objects():
    paths = [f"obs/item-{idx:03d}.jpg" for idx in range(205)]
    db = FakeRetentionDatabase(paths=paths)

    def handle_batch(batch_index: int, batch: list[str]) -> list[str]:
        assert len(batch) <= MAX_DELETE_BATCH_SIZE
        if batch_index == 1:
            # 90 deleted, 10 already absent, plus a duplicate and unrelated name
            return batch[:90] + [batch[0], "obs/unrelated.jpg"]
        if batch_index == 2:
            # All 100 deleted
            return list(batch)
        # Batch 3 (5 items): 2 deleted, 3 already absent
        return batch[:2]

    storage = FakeRetentionStorage(handler=handle_batch)
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db,
        storage=storage,
    )

    response = app.test_client().get(
        "/v1/internal/retention-purge",
        headers={"Authorization": "Bearer cron-secret-123"},
    )

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "storagePathsRequested": 205,
        "storageObjectsDeleted": 192,
        "storageObjectsMissing": 13,
        "storageObjectsFailed": 0,
    }
    assert [len(batch) for batch in storage.deleted_batches] == [100, 100, 5]


def test_retention_purge_continues_after_batch_storage_error_and_returns_503():
    paths = [f"obs/item-{idx:03d}.jpg" for idx in range(150)]
    db = FakeRetentionDatabase(paths=paths)

    def handle_batch(batch_index: int, batch: list[str]) -> list[str]:
        if batch_index == 1:
            raise StorageError("transient storage outage")
        return batch[:40]

    storage = FakeRetentionStorage(handler=handle_batch)
    summary = execute_retention_purge(db, storage)

    assert summary.to_dict() == {
        "storagePathsRequested": 150,
        "storageObjectsDeleted": 40,
        "storageObjectsMissing": 10,
        "storageObjectsFailed": 100,
    }
    assert [len(batch) for batch in storage.deleted_batches] == [100, 50]
    assert len(db.inserted_audit_rows) == 1

    # Also verify HTTP seam returns 503 SERVICE_UNAVAILABLE when any storage object fails
    db_http = FakeRetentionDatabase(paths=paths)
    storage_http = FakeRetentionStorage(handler=handle_batch)
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db_http,
        storage=storage_http,
    )
    response = app.test_client().post(
        "/v1/internal/retention-purge",
        headers={"Authorization": "Bearer cron-secret-123"},
    )
    assert response.status_code == 503
    assert response.get_json() == {
        "data": None,
        "feedback": {
            "opCode": OperationCode.SERVICE_UNAVAILABLE.value,
            "message": "The service is temporarily unavailable.",
        },
    }
    assert [len(batch) for batch in storage_http.deleted_batches] == [100, 50]
    assert len(db_http.inserted_audit_rows) == 1


def test_retention_purge_isolates_malformed_paths_without_aborting_valid_paths():
    paths = [
        "obs/valid-1.jpg",
        "../escape.jpg",
        "/leading/slash.jpg",
        "obs/valid-2.jpg",
        "",
    ]
    db = FakeRetentionDatabase(paths=paths)
    storage = FakeRetentionStorage()

    summary = execute_retention_purge(db, storage)

    assert summary.to_dict() == {
        "storagePathsRequested": 5,
        "storageObjectsDeleted": 2,
        "storageObjectsMissing": 0,
        "storageObjectsFailed": 3,
    }
    assert storage.deleted_batches == [["obs/valid-1.jpg", "obs/valid-2.jpg"]]


def test_retention_purge_audit_log_failure_is_best_effort_and_does_not_mask_outcome(caplog):
    db = FakeRetentionDatabase(
        paths=["obs/a.jpg"],
        audit_error=DatabaseError("audit insert failed"),
    )
    storage = FakeRetentionStorage()
    app = create_app(
        Settings(cron_secret="cron-secret-123"),
        db=db,
        storage=storage,
    )

    with caplog.at_level(logging.WARNING):
        response = app.test_client().post(
            "/v1/internal/retention-purge",
            headers={"Authorization": "Bearer cron-secret-123"},
        )

    assert response.status_code == 200
    assert response.get_json() == {
        "data": {
            "storagePathsRequested": 1,
            "storageObjectsDeleted": 1,
            "storageObjectsMissing": 0,
            "storageObjectsFailed": 0,
        },
        "feedback": {
            "opCode": OperationCode.RETENTION_PURGE_COMPLETED.value,
            "message": "Retention Purge completed.",
        },
    }
    assert "Audit Log" in caplog.text
    assert "cron-secret-123" not in caplog.text
    assert "obs/a.jpg" not in caplog.text


def test_retention_purge_logs_summary_counts_only_without_paths_or_secrets(caplog):
    secret_token = "super-secret-cron-token-xyz"
    paths = ["obs/sensitive-user-path-1.jpg", "../bad-path-secret.jpg", "obs/sensitive-user-path-2.jpg"]
    db = FakeRetentionDatabase(paths=paths)

    def handle_batch(_batch_index: int, _batch: list[str]) -> list[str]:
        raise StorageError("storage failed for obs/sensitive-user-path-1.jpg")

    storage = FakeRetentionStorage(handler=handle_batch)
    app = create_app(
        Settings(cron_secret=secret_token),
        db=db,
        storage=storage,
    )

    with caplog.at_level(logging.INFO):
        response = app.test_client().get(
            "/v1/internal/retention-purge",
            headers={"Authorization": f"Bearer {secret_token}"},
        )

    assert response.status_code == 503
    assert "storagePathsRequested=3" in caplog.text
    assert "storageObjectsDeleted=0" in caplog.text
    assert "storageObjectsMissing=0" in caplog.text
    assert "storageObjectsFailed=3" in caplog.text
    assert secret_token not in caplog.text
    assert "sensitive-user-path-1.jpg" not in caplog.text
    assert "sensitive-user-path-2.jpg" not in caplog.text
    assert "bad-path-secret.jpg" not in caplog.text


def test_retention_purge_endpoint_is_excluded_from_openapi():
    app = create_app(Settings.from_environment({}))
    document = app.test_client().get("/v1/openapi.json").get_json()

    assert "/v1/internal/retention-purge" not in document["paths"]


def test_vercel_json_configures_daily_retention_purge_cron():
    vercel_config = json.loads(
        (Path(__file__).resolve().parent.parent / "vercel.json").read_text(
            encoding="utf-8"
        )
    )

    assert "crons" in vercel_config
    assert {
        "path": "/v1/internal/retention-purge",
        "schedule": "0 18 * * *",
    } in vercel_config["crons"]

