from __future__ import annotations

import json
from datetime import date, datetime, timezone

import httpx
import pytest

from sentinel_api.config import Settings
from sentinel_api.storage import (
    DEFAULT_STORAGE_TIMEOUT_SECONDS,
    MAX_DELETE_BATCH_SIZE,
    MAX_OBJECT_BYTES,
    MAX_SIGN_BATCH_SIZE,
    MAX_SIGNED_READ_TTL_SECONDS,
    SignedUploadUrl,
    StorageError,
    StorageObject,
    StorageObjectNotFoundError,
    SupabaseStorage,
)

TEST_SETTINGS = Settings(
    supabase_url="https://sentinel.supabase.co",
    supabase_service_role_key="sb_secret_test",
    storage_bucket="observation-media",
)


def make_storage(handler, *, timeout: float = DEFAULT_STORAGE_TIMEOUT_SECONDS) -> SupabaseStorage:
    return SupabaseStorage(
        settings=TEST_SETTINGS,
        transport=httpx.MockTransport(handler),
        timeout=timeout,
    )


def test_create_signed_upload_url_normalizes_relative_url_and_sends_service_role():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "url": "/object/upload/sign/observation-media/observations/media-1.jpg?token=tok123",
                "token": "tok123",
            },
            request=request,
        )

    storage = make_storage(handler)
    result = storage.create_signed_upload_url("observations/media-1.jpg")

    assert result == SignedUploadUrl(
        signed_url="https://sentinel.supabase.co/storage/v1/object/upload/sign/observation-media/observations/media-1.jpg?token=tok123",
        token="tok123",
        path="observations/media-1.jpg",
    )
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert (
        str(seen[0].url)
        == "https://sentinel.supabase.co/storage/v1/object/upload/sign/observation-media/observations/media-1.jpg"
    )
    assert seen[0].headers["authorization"] == "Bearer sb_secret_test"
    assert seen[0].headers["apikey"] == "sb_secret_test"


def test_download_object_returns_bytes_and_content_type():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert (
            str(request.url)
            == "https://sentinel.supabase.co/storage/v1/object/observation-media/observations/media-1.jpg"
        )
        return httpx.Response(
            200,
            content=b"\xff\xd8\xff\xe0jpegdata",
            headers={"content-type": "image/jpeg"},
            request=request,
        )

    obj = make_storage(handler).download_object("observations/media-1.jpg")

    assert obj == StorageObject(content=b"\xff\xd8\xff\xe0jpegdata", content_type="image/jpeg")


def test_download_object_raises_not_found_and_enforces_10mb_cap():
    not_found_storage = make_storage(
        lambda req: httpx.Response(404, json={"message": "Object not found"}, request=req)
    )
    with pytest.raises(StorageObjectNotFoundError) as err:
        not_found_storage.download_object("observations/missing.jpg")
    assert "Object not found" not in str(err.value)

    supabase_400_not_found = make_storage(
        lambda req: httpx.Response(
            400,
            json={
                "statusCode": "404",
                "error": "not_found",
                "message": "Object not found",
                "code": "NoSuchKey",
            },
            request=req,
        )
    )
    with pytest.raises(StorageObjectNotFoundError) as err400:
        supabase_400_not_found.download_object("observations/missing.jpg")
    assert "Object not found" not in str(err400.value)

    generic_400 = make_storage(
        lambda req: httpx.Response(
            400,
            json={"statusCode": "400", "error": "InvalidRequest", "message": "bad"},
            request=req,
        )
    )
    with pytest.raises(StorageError) as generic_err:
        generic_400.download_object("observations/bad.jpg")
    assert not isinstance(generic_err.value, StorageObjectNotFoundError)

    oversized_storage = make_storage(
        lambda req: httpx.Response(
            200,
            content=b"x" * (MAX_OBJECT_BYTES + 1),
            headers={"content-type": "image/jpeg"},
            request=req,
        )
    )
    with pytest.raises(StorageError, match="size"):
        oversized_storage.download_object("observations/huge.jpg")


def test_overwrite_object_sends_put_with_upsert_header_and_enforces_size():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"Key": "observation-media/observations/media-1.jpg"}, request=request)

    storage = make_storage(handler)
    storage.overwrite_object(
        "observations/media-1.jpg",
        b"stripped-image-bytes",
        content_type="image/jpeg",
    )

    assert len(seen) == 1
    assert seen[0].method == "PUT"
    assert (
        str(seen[0].url)
        == "https://sentinel.supabase.co/storage/v1/object/observation-media/observations/media-1.jpg"
    )
    assert seen[0].headers["content-type"] == "image/jpeg"
    assert seen[0].headers["x-upsert"] == "true"
    assert seen[0].content == b"stripped-image-bytes"

    with pytest.raises(ValueError, match="size"):
        storage.overwrite_object(
            "observations/media-1.jpg",
            b"x" * (MAX_OBJECT_BYTES + 1),
            content_type="image/jpeg",
        )
    with pytest.raises(ValueError, match="empty"):
        storage.overwrite_object(
            "observations/media-1.jpg",
            b"",
            content_type="image/jpeg",
        )


def test_delete_objects_batches_prefixes_and_noops_on_empty():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[
                {"name": "observations/media-1.jpg"},
                {"name": "observations/media-2.jpg"},
            ],
            request=request,
        )

    storage = make_storage(handler)

    assert storage.delete_objects([]) == []
    assert seen == []

    deleted = storage.delete_objects(
        ["observations/media-1.jpg", "observations/media-2.jpg"]
    )
    assert deleted == ["observations/media-1.jpg", "observations/media-2.jpg"]
    assert len(seen) == 1
    assert seen[0].method == "DELETE"
    assert (
        str(seen[0].url)
        == "https://sentinel.supabase.co/storage/v1/object/observation-media"
    )
    assert json.loads(seen[0].content.decode()) == {
        "prefixes": ["observations/media-1.jpg", "observations/media-2.jpg"]
    }


def test_delete_objects_enforces_batch_limit():
    storage = make_storage(lambda req: httpx.Response(200, json=[], request=req))
    paths = [f"observations/media-{i}.jpg" for i in range(MAX_DELETE_BATCH_SIZE + 1)]
    with pytest.raises(ValueError, match="batch"):
        storage.delete_objects(paths)


def test_create_signed_read_url_validates_ttl_exif_and_normalizes_url():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"signedURL": "/object/sign/observation-media/observations/media-1.jpg?token=abc"},
            request=request,
        )

    storage = make_storage(handler)
    url = storage.create_signed_read_url(
        "observations/media-1.jpg",
        exif_stripped_at="2026-12-07T12:00:00Z",
        expires_in=120,
    )

    assert (
        url
        == "https://sentinel.supabase.co/storage/v1/object/sign/observation-media/observations/media-1.jpg?token=abc"
    )
    assert seen[0].method == "POST"
    assert json.loads(seen[0].content.decode()) == {"expiresIn": 120}

    url_from_dt = storage.create_signed_read_url(
        "observations/media-1.jpg",
        exif_stripped_at=datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc),
    )
    assert url_from_dt.startswith("https://sentinel.supabase.co/storage/v1/")
    assert len(seen) == 2

    for unstripped in (None, "", "   ", date(2026, 12, 7)):
        with pytest.raises(ValueError, match="exif_stripped_at"):
            storage.create_signed_read_url(
                "observations/media-1.jpg",
                exif_stripped_at=unstripped,  # type: ignore[arg-type]
            )
    assert len(seen) == 2

    for invalid_ttl in (0, -5, MAX_SIGNED_READ_TTL_SECONDS + 1, True):
        with pytest.raises(ValueError, match="expires_in"):
            storage.create_signed_read_url(
                "observations/media-1.jpg",
                exif_stripped_at="2026-12-07T12:00:00Z",
                expires_in=invalid_ttl,
            )


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/observations/media-1.jpg",
        "observations/../secret.jpg",
        "observations//media-1.jpg",
        "observations\\media-1.jpg",
        "observations/media 1.jpg",
    ],
)
def test_storage_rejects_unsafe_paths(bad_path):
    storage = make_storage(lambda req: httpx.Response(200, json={}, request=req))
    with pytest.raises(ValueError, match="storage path"):
        storage.create_signed_upload_url(bad_path)


@pytest.mark.parametrize("timeout", [0.0, -2.0, 10.0])
def test_storage_rejects_out_of_bounds_timeout(timeout):
    with pytest.raises(ValueError, match="timeout"):
        make_storage(lambda req: httpx.Response(200, json={}, request=req), timeout=timeout)


def test_storage_errors_never_leak_upstream_text():
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            json={"message": "internal s3 bucket credentials error"},
            request=request,
        )

    with pytest.raises(StorageError) as err:
        make_storage(fail_handler).create_signed_upload_url("observations/media-1.jpg")
    assert "internal s3 bucket credentials error" not in str(err.value)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private socket read timeout", request=request)

    with pytest.raises(StorageError) as timeout_err:
        make_storage(timeout_handler).download_object("observations/media-1.jpg")
    assert "private socket read timeout" not in str(timeout_err.value)


def test_create_signed_read_urls_batches_paths_normalizes_and_omits_item_errors(caplog):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "error": None,
                    "path": "observations/media-1.jpg",
                    "signedURL": "/object/sign/observation-media/observations/media-1.jpg?token=t1",
                },
                {
                    "error": "Object not found",
                    "path": "observations/media-2.jpg",
                    "signedURL": None,
                },
            ],
            request=request,
        )

    storage = make_storage(handler)

    assert storage.create_signed_read_urls([]) == {}
    assert seen == []

    with caplog.at_level("WARNING"):
        urls = storage.create_signed_read_urls(
            [
                ("observations/media-1.jpg", "2026-12-07T12:00:00Z"),
                ("observations/media-2.jpg", datetime(2026, 12, 7, 12, 5, tzinfo=timezone.utc)),
                ("observations/media-1.jpg", "2026-12-07T12:00:00Z"),
            ],
            expires_in=180,
        )

    assert urls == {
        "observations/media-1.jpg": (
            "https://sentinel.supabase.co/storage/v1/object/sign/"
            "observation-media/observations/media-1.jpg?token=t1"
        )
    }
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "https://sentinel.supabase.co/storage/v1/object/sign/observation-media"
    assert json.loads(seen[0].content.decode()) == {
        "expiresIn": 180,
        "paths": ["observations/media-1.jpg", "observations/media-2.jpg"],
    }
    assert "Object not found" not in caplog.text


def test_create_signed_read_urls_rejects_unstripped_invalid_ttl_oversized_and_5xx():
    seen: list[httpx.Request] = []

    def fail_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(503, json={"message": "storage down"}, request=request)

    storage = make_storage(fail_handler)

    with pytest.raises(ValueError, match="exif_stripped_at"):
        storage.create_signed_read_urls(
            [
                ("observations/media-1.jpg", "2026-12-07T12:00:00Z"),
                ("observations/media-2.jpg", None),
            ]
        )

    with pytest.raises(ValueError, match="expires_in"):
        storage.create_signed_read_urls(
            [("observations/media-1.jpg", "2026-12-07T12:00:00Z")],
            expires_in=0,
        )

    oversized = [
        (f"observations/media-{i}.jpg", "2026-12-07T12:00:00Z")
        for i in range(MAX_SIGN_BATCH_SIZE + 1)
    ]
    with pytest.raises(ValueError, match="batch"):
        storage.create_signed_read_urls(oversized)

    assert seen == []

    with pytest.raises(StorageError):
        storage.create_signed_read_urls(
            [("observations/media-1.jpg", "2026-12-07T12:00:00Z")]
        )
    assert len(seen) == 1
