from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from sentinel_api.ai_analysis import DatabaseAiRateLimiter
from sentinel_api.media import UnsupportedMediaTypeError
from sentinel_api.errors import (
    ValidationError,
)
from sentinel_api.observations import (
    _prepare_media,
    parse_create_observation_request,
    parse_update_observation_request,
    update_my_observation,
)
from sentinel_api.storage import StorageObject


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
