from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from app import create_app
from sentinel_api.ai_analysis import DatabaseAiRateLimiter
from sentinel_api.config import Settings
from sentinel_api.media import UnsupportedMediaTypeError
from sentinel_api.errors import (
    ObservationConflictError,
    ObservationInvalidStatusError,
    ObservationMediaNotReadyError,
    ValidationError,
)
from sentinel_api.jwt_verifier import Session
from sentinel_api.operation_codes import OperationCode
from sentinel_api.observations import (
    _prepare_media,
    get_my_observation,
    list_my_observations,
    parse_create_observation_request,
    parse_update_observation_request,
    submit_observation,
    update_my_observation,
    withdraw_my_observation,
)
from sentinel_api.storage import StorageObject, StorageObjectNotFoundError


def test_create_observation_request_accepts_web_and_mobile_note_fields():
    client_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    parsed_uuid, fields, media_ids = parse_create_observation_request(
        {
            "clientUuid": client_uuid,
            "wildlifeCategory": "bird",
            "observedOn": "2020-01-02",
            "exactLocation": {"latitude": 10.1, "longitude": 124.8},
            "isSensitive": False,
            "fieldNotes": "Seen near the river",
            "habitatNotes": "Mangrove",
            "behaviorNotes": "Foraging",
            "mediaIds": [media_uuid],
        }
    )

    assert parsed_uuid == client_uuid
    assert fields["description"] == "Seen near the river"
    assert fields["habitat_notes"] == "Mangrove"
    assert fields["behavior_notes"] == "Foraging"
    assert media_ids == [media_uuid]


@pytest.mark.parametrize(
    ("extra", "expected_taxon"),
    [
        ({"taxonId": "dddddddd-dddd-4ddd-8ddd-dddddddddddd"}, "dddddddd-dddd-4ddd-8ddd-dddddddddddd"),
        ({"claimedName": "Kingfisher"}, None),
    ],
)
def test_create_observation_accepts_optional_taxon_or_claimed_name(extra, expected_taxon):
    body = {
        "clientUuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "wildlifeCategory": "bird",
        "observedOn": "2020-01-02",
        "exactLocation": {"latitude": 10.1, "longitude": 124.8},
        "isSensitive": False,
        "mediaIds": ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"],
        **extra,
    }

    _, values, _ = parse_create_observation_request(body)

    assert values["taxon_uuid"] == expected_taxon
    if "claimedName" in extra:
        assert values["claimed_common_name"] == "Kingfisher"


def test_create_observation_rejects_taxon_and_claimed_name_together():
    with pytest.raises(ValidationError, match="choose a Taxon or a Claimed Name"):
        parse_create_observation_request(
            {
                "clientUuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "wildlifeCategory": "bird",
                "observedOn": "2020-01-02",
                "exactLocation": {"latitude": 10.1, "longitude": 124.8},
                "isSensitive": False,
                "mediaIds": ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"],
                "taxonId": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                "claimedName": "Kingfisher",
            }
        )


def test_update_observation_requires_at_least_one_field():
    with pytest.raises(ValidationError):
        parse_update_observation_request({})

    fields, media_ids = parse_update_observation_request(
        {"fieldNotes": "Added context"}
    )

    assert fields == {"description": "Added context"}
    assert media_ids is None


def test_update_rejects_claimed_name_when_an_existing_taxon_is_kept():
    class ExistingObservationDb:
        def get_one(self, *_args, **_kwargs):
            return {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "createdBy": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                "status": "needs_changes",
                "taxonUuid": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
            }

    with pytest.raises(ValidationError, match="choose a Taxon or a Claimed Name"):
        update_my_observation(
            ExistingObservationDb(),
            storage=None,
            account_uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            observation_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            payload={"claimed_common_name": "New claim"},
            media_uuids=None,
            ai_provider=None,
            ai_rate_limiter=DatabaseAiRateLimiter(),
        )


def test_submit_replays_existing_same_owner_observation_without_reprocessing_media(monkeypatch):
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    client_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    existing = {"uuid": client_uuid, "createdBy": account_uuid, "status": "submitted"}

    class ExistingObservationDb:
        def get_by_uuid(self, table, row_uuid, **_kwargs):
            assert table == "observation"
            assert row_uuid == client_uuid
            return existing

        def apply_contributor_observation_action(self, **_kwargs):
            raise AssertionError("a replay must not call the lifecycle RPC")

    monkeypatch.setattr(
        "sentinel_api.observations._project_my_observations",
        lambda _db, _storage, rows: list(rows),
    )

    observation, created = submit_observation(
        ExistingObservationDb(),
        storage=None,
        account_uuid=account_uuid,
        client_uuid=client_uuid,
        payload={},
        media_uuids=["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"],
        ai_provider=None,
        ai_rate_limiter=DatabaseAiRateLimiter(),
    )

    assert observation == existing
    assert created is False


def test_submit_rejects_client_uuid_owned_by_another_account():
    class ExistingObservationDb:
        def get_by_uuid(self, *_args, **_kwargs):
            return {"uuid": "observation", "createdBy": "another-account"}

    with pytest.raises(ObservationConflictError):
        submit_observation(
            ExistingObservationDb(),
            storage=None,
            account_uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            client_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            payload={},
            media_uuids=[],
            ai_provider=None,
            ai_rate_limiter=DatabaseAiRateLimiter(),
        )


def test_submit_rejects_media_not_owned_by_contributor_before_lifecycle_write():
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    client_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    class OtherContributorMediaDb:
        def __init__(self):
            self.media_filters = None
            self.lifecycle_calls = 0

        def get_by_uuid(self, table, row_uuid, **_kwargs):
            assert table == "observation"
            assert row_uuid == client_uuid
            return None

        def list_page(self, table, *, filters, **_kwargs):
            assert table == "observation_media"
            self.media_filters = filters
            # The server-side owner filter correctly makes another account's
            # media indistinguishable from a missing media reference.
            return []

        def apply_contributor_observation_action(self, **_kwargs):
            self.lifecycle_calls += 1
            raise AssertionError("invalid media must be rejected before any write")

    db = OtherContributorMediaDb()

    with pytest.raises(ObservationMediaNotReadyError):
        submit_observation(
            db,
            storage=None,
            account_uuid=account_uuid,
            client_uuid=client_uuid,
            payload={},
            media_uuids=[media_uuid],
            ai_provider=None,
            ai_rate_limiter=DatabaseAiRateLimiter(),
        )

    assert [(item.column, item.operator, item.value) for item in db.media_filters] == [
        ("uuid", "in", [media_uuid]),
        ("createdBy", "eq", account_uuid),
        ("archivedAt", "is", None),
    ]
    assert db.lifecycle_calls == 0


def test_my_observation_reads_apply_owner_and_archive_filters(monkeypatch):
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    observation_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    class OwnedObservationDb:
        def list_page(self, table, **kwargs):
            assert table == "observation"
            self.list_filters = kwargs["filters"]
            return [{"uuid": observation_uuid, "createdBy": account_uuid}]

        def get_one(self, table, **kwargs):
            assert table == "observation"
            self.get_filters = kwargs["filters"]
            return {"uuid": observation_uuid, "createdBy": account_uuid}

    db = OwnedObservationDb()
    monkeypatch.setattr(
        "sentinel_api.observations._project_my_observations",
        lambda _db, _storage, rows: list(rows),
    )

    listed = list_my_observations(
        db, storage=None, account_uuid=account_uuid, args={}
    )
    detailed = get_my_observation(
        db,
        storage=None,
        account_uuid=account_uuid,
        observation_uuid=observation_uuid,
    )

    assert listed[0]["uuid"] == detailed["uuid"] == observation_uuid
    assert [(item.column, item.operator, item.value) for item in db.list_filters] == [
        ("createdBy", "eq", account_uuid),
        ("archivedAt", "is", None),
    ]
    assert [(item.column, item.operator, item.value) for item in db.get_filters] == [
        ("uuid", "eq", observation_uuid),
        ("createdBy", "eq", account_uuid),
        ("archivedAt", "is", None),
    ]


def test_update_resubmits_only_through_atomic_lifecycle_action(monkeypatch):
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    observation_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    existing = {
        "uuid": observation_uuid,
        "createdBy": account_uuid,
        "status": "needs_changes",
        "taxonUuid": None,
    }

    class NeedsChangesDb:
        def __init__(self):
            self.action = None

        def get_one(self, *_args, **_kwargs):
            return existing

        def apply_contributor_observation_action(self, **kwargs):
            self.action = kwargs
            return {"outcome": "updated", "removedStoragePaths": []}

    db = NeedsChangesDb()
    monkeypatch.setattr(
        "sentinel_api.observations._project_my_observations",
        lambda _db, _storage, rows: list(rows),
    )

    updated = update_my_observation(
        db,
        storage=None,
        account_uuid=account_uuid,
        observation_uuid=observation_uuid,
        payload={"is_sensitive": True},
        media_uuids=None,
        ai_provider=None,
        ai_rate_limiter=DatabaseAiRateLimiter(),
    )

    assert updated["uuid"] == observation_uuid
    assert db.action == {
        "operation": "update",
        "actor": account_uuid,
        "observation_uuid": observation_uuid,
        "payload": {"is_sensitive": True},
        "media_uuids": None,
    }


def test_withdraw_maps_database_status_conflict_to_lifecycle_error():
    class ClaimedObservationDb:
        def apply_contributor_observation_action(self, **kwargs):
            assert kwargs["operation"] == "withdraw"
            return {"outcome": "invalid_status"}

    with pytest.raises(ObservationInvalidStatusError):
        withdraw_my_observation(
            ClaimedObservationDb(),
            account_uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            observation_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        )


@pytest.mark.parametrize("consent_notice_uuid", [None, "old-notice"])
def test_withdraw_endpoint_requires_current_consent(consent_notice_uuid):
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"

    class UnconsentedDb:
        def __init__(self):
            self.lifecycle_calls = 0

        def get_by_uuid(self, table, row_uuid):
            assert table == "profile"
            assert row_uuid == account_uuid
            return {
                "role": "contributor",
                "displayName": "Field contributor",
                "consentNoticeUuid": consent_notice_uuid,
                "consentGivenAt": None if consent_notice_uuid is None else "2025-01-01T00:00:00Z",
                "licenseAcceptedAt": None if consent_notice_uuid is None else "2025-01-01T00:00:00Z",
                "archivedAt": None,
            }

        def current_privacy_notice_uuid(self):
            return "current-notice"

        def apply_contributor_observation_action(self, **_kwargs):
            self.lifecycle_calls += 1
            raise AssertionError("Consent must be checked before withdrawal")

    db = UnconsentedDb()
    app = create_app(
        Settings.from_environment({}),
        verifier=lambda token: Session(account_uuid=account_uuid, access_token=token)
        if token == "valid-token"
        else None,
        db=db,
    )

    response = app.test_client().post(
        "/v1/observations/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/withdraw",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == OperationCode.CONSENT_REQUIRED.value
    assert db.lifecycle_calls == 0


@pytest.mark.parametrize("notice_uuid", [None, "outdated-notice"])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/v1/observations"),
        ("patch", "/v1/observations/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        ("post", "/v1/observations/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/withdraw"),
        ("post", "/v1/uploads"),
        ("post", "/v1/uploads/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/complete"),
        ("post", "/v1/me/observations/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/ai/retry"),
    ],
)
def test_all_contributor_write_routes_block_missing_or_stale_consent(method, path, notice_uuid):
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"

    class ConsentGateDb:
        def get_by_uuid(self, table, row_uuid):
            assert table == "profile" and row_uuid == account_uuid
            current = notice_uuid is not None
            return {
                "role": "contributor",
                "displayName": "Field contributor",
                "consentNoticeUuid": notice_uuid,
                "consentGivenAt": "2026-01-01T00:00:00Z" if current else None,
                "licenseAcceptedAt": "2026-01-01T00:00:00Z" if current else None,
                "archivedAt": None,
            }

        def current_privacy_notice_uuid(self):
            return "current-notice"

    app = create_app(
        Settings.from_environment({}),
        verifier=lambda token: Session(account_uuid=account_uuid, access_token=token),
        db=ConsentGateDb(),
    )

    response = app.test_client().open(
        path,
        method=method.upper(),
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 403, f"{method.upper()} {path}"
    assert response.get_json() == {
        "data": None,
        "feedback": {
            "opCode": OperationCode.CONSENT_REQUIRED.value,
            "message": "Current Contributor Consent is required.",
        },
    }


def test_observation_attachment_sanitizes_unprocessed_media_once():
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    source = BytesIO()
    image = Image.new("RGB", (4, 3), "white")
    exif = Image.Exif()
    exif[271] = "camera model"
    image.save(source, format="JPEG", exif=exif)

    class FakeDatabase:
        def __init__(self):
            self.media = {
                "uuid": media_uuid,
                "observationUuid": None,
                "storagePath": "observations/media",
                "fileType": "image/jpeg",
                "fileSize": len(source.getvalue()),
                "exifStrippedAt": None,
                "createdBy": account_uuid,
            }
            self.audit_rows = []
            self.media_updates = 0

        def list_page(self, *_args, **_kwargs):
            return [self.media]

        def get_one(self, table, **_kwargs):
            return self.media if table == "observation_media" else None

        def update(self, table, values, **_kwargs):
            assert table == "observation_media"
            self.media.update(values)
            self.media_updates += 1
            return [dict(self.media)]

        def insert(self, table, row):
            self.audit_rows.append((table, dict(row)))
            return dict(row)

    class FakeStorage:
        def __init__(self, content):
            self.content = content
            self.downloads = 0
            self.overwrites = []
            self.deleted = []

        def download_object(self, _path):
            self.downloads += 1
            return StorageObject(self.content, "image/jpeg")

        def overwrite_object(self, _path, content, *, content_type):
            self.overwrites.append((content, content_type))
            self.content = content

        def delete_objects(self, paths):
            self.deleted.extend(paths)
            return []

    db = FakeDatabase()
    storage = FakeStorage(source.getvalue())

    for _ in range(2):
        _prepare_media(
            db,
            storage,
            account_uuid=account_uuid,
            media_uuids=[media_uuid],
            observation_uuid=None,
        )

    assert storage.downloads == 1
    assert len(storage.overwrites) == 1
    assert db.media_updates == 1
    assert db.media["exifStrippedAt"]
    assert db.media["fileSize"] == len(storage.content)
    with Image.open(BytesIO(storage.content)) as output:
        assert output.getexif() == {}
    assert [row[1]["action"] for row in db.audit_rows] == [
        "media.exif_stripped"
    ]


def test_observation_attachment_rejects_and_deletes_invalid_media():
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    class FakeDatabase:
        def __init__(self):
            self.media = {
                "uuid": media_uuid,
                "observationUuid": None,
                "storagePath": "observations/media",
                "fileType": "image/jpeg",
                "fileSize": 12,
                "exifStrippedAt": None,
                "createdBy": account_uuid,
            }

        def list_page(self, *_args, **_kwargs):
            return [self.media]

        def get_one(self, table, **_kwargs):
            return self.media if table == "observation_media" else None

    class FakeStorage:
        def __init__(self):
            self.deleted = []

        def download_object(self, _path):
            return StorageObject(b"not an image", "image/jpeg")

        def delete_objects(self, paths):
            self.deleted.extend(paths)
            return []

    db = FakeDatabase()
    storage = FakeStorage()
    with pytest.raises(UnsupportedMediaTypeError):
        _prepare_media(
            db,
            storage,
            account_uuid=account_uuid,
            media_uuids=[media_uuid],
            observation_uuid=None,
        )
    assert storage.deleted == ["observations/media"]
    assert db.media["exifStrippedAt"] is None


def test_observation_attachment_with_missing_storage_object_returns_media_not_ready():
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    notice_uuid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    client_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    class FakeDatabase:
        def __init__(self):
            self.media = {
                "uuid": media_uuid,
                "observationUuid": None,
                "storagePath": f"observations/{media_uuid}",
                "fileType": "image/jpeg",
                "fileSize": 128,
                "exifStrippedAt": None,
                "createdBy": account_uuid,
                "archivedAt": None,
            }
            self.audit_rows = []
            self.attachment_actions = []

        def current_privacy_notice_uuid(self):
            return notice_uuid

        def get_by_uuid(self, table, _row_uuid, **_kwargs):
            if table == "profile":
                return {
                    "uuid": account_uuid,
                    "role": "contributor",
                    "displayName": "Contributor",
                    "consentNoticeUuid": notice_uuid,
                    "consentGivenAt": "2026-12-01T00:00:00Z",
                    "licenseAcceptedAt": "2026-12-01T00:00:00Z",
                    "archivedAt": None,
                }
            assert table == "observation"
            return None

        def list_page(self, table, **_kwargs):
            assert table == "observation_media"
            return [self.media]

        def get_one(self, table, **_kwargs):
            assert table == "observation_media"
            return self.media

        def update(self, *_args, **_kwargs):
            raise AssertionError("missing media must not be updated")

        def insert(self, table, row):
            assert table == "audit_log"
            self.audit_rows.append(dict(row))
            return dict(row)

        def apply_contributor_observation_action(self, **kwargs):
            self.attachment_actions.append(kwargs)
            return {"outcome": "created"}

    class FakeStorage:
        def download_object(self, _path):
            raise StorageObjectNotFoundError("missing")

        def overwrite_object(self, *_args, **_kwargs):
            raise AssertionError("missing media must not be overwritten")

        def delete_objects(self, _paths):
            return []

    db = FakeDatabase()
    storage = FakeStorage()

    def verifier(token):
        if token != "contributor-token":
            return None
        return Session(access_token=token, account_uuid=account_uuid)

    app = create_app(Settings(), verifier=verifier, db=db, storage=storage)
    response = app.test_client().post(
        "/v1/observations",
        headers={"Authorization": "Bearer contributor-token"},
        json={
            "clientUuid": client_uuid,
            "claimedName": "Unknown bird",
            "wildlifeCategory": "bird",
            "observedOn": "2026-12-10",
            "exactLocation": {"latitude": 10.1, "longitude": 124.8},
            "isSensitive": False,
            "mediaIds": [media_uuid],
        },
    )

    assert response.status_code == 409
    assert response.get_json()["feedback"]["opCode"] == OperationCode.MEDIA_NOT_READY.value
    assert db.media["observationUuid"] is None
    assert db.media["exifStrippedAt"] is None
    assert db.attachment_actions == []
    assert db.audit_rows == []
