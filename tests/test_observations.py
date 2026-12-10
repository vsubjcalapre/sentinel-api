from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO

import pytest
from PIL import Image

from sentinel_api.ai_analysis import DatabaseAiRateLimiter
from sentinel_api.errors import (
    ObservationMediaNotReadyError,
    ValidationError,
)
from sentinel_api.observation_media import strip_image_metadata
from sentinel_api.observations import (
    create_upload,
    parse_create_observation_request,
    parse_update_observation_request,
    submit_observation,
    update_my_observation,
)
from sentinel_api.storage import SignedUploadUrl, StorageObject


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


def test_update_observation_requires_at_least_one_field():
    with pytest.raises(ValidationError):
        parse_update_observation_request({})

    fields, media_ids = parse_update_observation_request(
        {"fieldNotes": "Added context"}
    )

    assert fields == {"description": "Added context"}
    assert media_ids is None


def test_create_upload_records_audit_entry_with_media_identity_only():
    class FakeDatabase:
        def __init__(self) -> None:
            self.inserted: list[tuple[str, dict[str, object]]] = []

        def insert(self, table, row):
            self.inserted.append((table, dict(row)))
            return dict(row)

    class FakeStorage:
        def create_signed_upload_url(self, path):
            return SignedUploadUrl(
                signed_url=f"https://storage.example/{path}?token=secret",
                token="secret",
                path=path,
            )

    db = FakeDatabase()
    result = create_upload(
        db,
        FakeStorage(),
        account_uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        file_type="image/jpeg",
        file_size=2048,
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    media_row, audit_row = db.inserted
    assert media_row[0] == "observation_media"
    assert media_row[1]["uuid"] == result["mediaId"]
    assert audit_row == (
        "audit_log",
        {
            "action": "upload.url_issued",
            "entityType": "observation_media",
            "entityUuid": result["mediaId"],
            "createdBy": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        },
    )
    assert result["storagePath"] == media_row[1]["storagePath"]
    assert result["expiresAt"] == "2026-01-01T02:00:00+00:00"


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


def test_submission_rejects_uploaded_media_with_mismatched_contents():
    account_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    media_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    observation_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    class FakeDatabase:
        def get_by_uuid(self, *_args, **_kwargs):
            return None

        def list_page(self, *_args, **_kwargs):
            return [
                {
                    "uuid": media_uuid,
                    "observationUuid": None,
                    "storagePath": "observations/media",
                    "fileType": "image/jpeg",
                    "createdBy": account_uuid,
                }
            ]

    class FakeStorage:
        def download_object(self, _path):
            return StorageObject(b"not an image", "image/jpeg")

    with pytest.raises(ObservationMediaNotReadyError):
        submit_observation(
            FakeDatabase(),
            FakeStorage(),
            account_uuid=account_uuid,
            client_uuid=observation_uuid,
            payload={},
            media_uuids=[media_uuid],
            ai_provider=None,
            ai_rate_limiter=DatabaseAiRateLimiter(),
        )


def test_strip_image_metadata_removes_exif_and_checks_declared_format():
    source = BytesIO()
    image = Image.new("RGB", (2, 2), "white")
    exif = Image.Exif()
    exif[271] = "camera model"
    image.save(source, format="JPEG", exif=exif)

    sanitized = strip_image_metadata(source.getvalue(), content_type="image/jpeg")

    with Image.open(BytesIO(sanitized)) as output:
        assert output.getexif() == {}

    with pytest.raises(ValidationError):
        strip_image_metadata(source.getvalue(), content_type="image/png")
