from __future__ import annotations

import base64
import copy
import io
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from PIL import ExifTags, Image, ImageCms
from PIL.PngImagePlugin import PngInfo

from app import create_app
from sentinel_api.audit import AuditAction
from sentinel_api.config import Settings
from sentinel_api.database import DatabaseError, QueryFilter
from sentinel_api.jwt_verifier import Session
from sentinel_api.media import (
    MAX_FILE_SIZE,
    MAX_IMAGE_PIXELS,
    MAX_LONG_EDGE,
    SIGNED_UPLOAD_FALLBACK_TTL,
    MediaTooLargeError,
    UnsupportedMediaTypeError,
    sanitize_image,
    signed_upload_expires_at,
    storage_path_for,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.storage import (
    MAX_OBJECT_BYTES,
    SignedUploadUrl,
    StorageError,
    StorageObject,
    StorageObjectNotFoundError,
    StorageObjectTooLargeError,
    SupabaseStorage,
)

NOTICE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CONTRIBUTOR = "11111111-1111-4111-8111-111111111111"
NEWCOMER = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
MEDIA_ID = "55555555-5555-4555-8555-555555555555"
ISSUED_AT = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

LEAK_MARKER = "SentinelLeakMarker"
GPS_IFD = {
    ExifTags.GPS.GPSLatitudeRef: "N",
    ExifTags.GPS.GPSLatitude: (10.0, 41.0, 13.0),
    ExifTags.GPS.GPSLongitudeRef: "E",
    ExifTags.GPS.GPSLongitude: (124.0, 48.0, 2.0),
}
XMP_PACKET = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
    'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" '
    f'exif:GPSLatitude="10,41.2N" exif:Make="{LEAK_MARKER}"/>'
    "</rdf:RDF></x:xmpmeta>"
).encode()
# Byte patterns that would reveal leftover metadata in any of the formats.
LEAK_PATTERNS = (
    LEAK_MARKER.encode(),
    b"Exif\x00\x00",
    b"http://ns.adobe.com/",
    b"adobe:ns:meta",
    b"tEXt",
    b"iTXt",
    b"zTXt",
    b"eXIf",
    b"iCCP",
    b"ICCP",
    b"EXIF",
    b"XMP ",
    b"ICC_PROFILE",
)


# ---- fixtures ----------------------------------------------------------------


def _exif_with_gps(orientation: int = 1) -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = LEAK_MARKER
    exif[ExifTags.Base.Model] = "Field Phone"
    exif[ExifTags.Base.Orientation] = orientation
    exif[ExifTags.IFD.GPSInfo] = GPS_IFD
    return exif


def _icc_profile() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _two_tone(mode: str = "RGB", size: tuple[int, int] = (64, 32)) -> Image.Image:
    """Left half red, right half blue (alpha opaque when present)."""
    image = Image.new("RGB", size, (220, 0, 0))
    image.paste((0, 0, 220), (size[0] // 2, 0, size[0], size[1]))
    return image.convert(mode)


def _jpeg_with_gps(orientation: int = 1) -> bytes:
    buffer = io.BytesIO()
    _two_tone().save(
        buffer,
        format="JPEG",
        exif=_exif_with_gps(orientation),
        xmp=XMP_PACKET,
        icc_profile=_icc_profile(),
        comment=LEAK_MARKER.encode(),
        quality=95,
    )
    return buffer.getvalue()


def _png_with_gps() -> bytes:
    info = PngInfo()
    info.add_text("Comment", LEAK_MARKER)
    info.add_text("Location", LEAK_MARKER, zip=True)
    info.add_itxt("XML:com.adobe.xmp", XMP_PACKET.decode())
    buffer = io.BytesIO()
    _two_tone("RGBA").save(
        buffer,
        format="PNG",
        pnginfo=info,
        exif=_exif_with_gps(),
        icc_profile=_icc_profile(),
    )
    return buffer.getvalue()


def _webp_with_gps(*, lossless: bool = False) -> bytes:
    buffer = io.BytesIO()
    _two_tone().save(
        buffer,
        format="WEBP",
        exif=_exif_with_gps(),
        xmp=XMP_PACKET,
        icc_profile=_icc_profile(),
        lossless=lossless,
    )
    return buffer.getvalue()


FIXTURES = {
    "image/jpeg": _jpeg_with_gps,
    "image/png": _png_with_gps,
    "image/webp": _webp_with_gps,
}


def _assert_has_gps(content: bytes) -> None:
    with Image.open(io.BytesIO(content)) as image:
        assert image.getexif().get_ifd(ExifTags.IFD.GPSInfo), "fixture must carry GPS"


def _assert_no_metadata(content: bytes, expected_format: str) -> None:
    with Image.open(io.BytesIO(content)) as image:
        image.load()
        assert image.format == expected_format
        assert len(image.getexif()) == 0
        assert not image.getexif().get_ifd(ExifTags.IFD.GPSInfo)
        for key in ("exif", "xmp", "XML:com.adobe.xmp", "icc_profile", "comment"):
            assert key not in image.info
        if expected_format == "PNG":
            assert image.text == {}
    for pattern in LEAK_PATTERNS:
        assert pattern not in content, pattern


# ---- sanitize_image ----------------------------------------------------------


@pytest.mark.parametrize(
    ("file_type", "pil_format"),
    [("image/jpeg", "JPEG"), ("image/png", "PNG"), ("image/webp", "WEBP")],
)
def test_sanitize_image_removes_gps_exif_xmp_icc_and_text(file_type, pil_format):
    original = FIXTURES[file_type]()
    _assert_has_gps(original)
    assert LEAK_MARKER.encode() in original

    result = sanitize_image(original, file_type)

    assert result.file_type == file_type
    _assert_no_metadata(result.content, pil_format)
    assert (result.width, result.height) == (64, 32)


def test_sanitize_image_keeps_png_alpha_and_lossless_webp():
    png = sanitize_image(_png_with_gps(), "image/png")
    with Image.open(io.BytesIO(png.content)) as image:
        assert image.mode == "RGBA"

    lossless = _webp_with_gps(lossless=True)
    result = sanitize_image(lossless, "image/webp")
    assert b"VP8L" in result.content
    _assert_no_metadata(result.content, "WEBP")


def test_sanitize_image_applies_exif_orientation_to_pixels():
    # Orientation 6 means "rotate 90 degrees clockwise to display".
    result = sanitize_image(_jpeg_with_gps(orientation=6), "image/jpeg")

    assert (result.width, result.height) == (32, 64)
    with Image.open(io.BytesIO(result.content)) as image:
        rgb = image.convert("RGB")
        top = rgb.getpixel((16, 8))
        bottom = rgb.getpixel((16, 56))
    assert top[0] > 150 and top[2] < 80  # the left (red) half is now on top
    assert bottom[2] > 150 and bottom[0] < 80
    _assert_no_metadata(result.content, "JPEG")


@pytest.mark.parametrize(
    ("size", "expected"),
    [((5000, 1000), (MAX_LONG_EDGE, 819)), ((1000, 5000), (819, MAX_LONG_EDGE))],
)
def test_sanitize_image_shrinks_the_long_edge_keeping_aspect_ratio(size, expected):
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 120, 40)).save(buffer, format="PNG")

    result = sanitize_image(buffer.getvalue(), "image/png")

    assert (result.width, result.height) == expected
    with Image.open(io.BytesIO(result.content)) as image:
        assert image.size == expected


def test_sanitize_image_never_enlarges_small_or_exact_size_images():
    for size in ((64, 32), (MAX_LONG_EDGE, 10)):
        buffer = io.BytesIO()
        Image.new("RGB", size).save(buffer, format="PNG")
        assert sanitize_image(buffer.getvalue(), "image/png").width == size[0]


def test_sanitize_image_applies_orientation_before_shrinking():
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    buffer = io.BytesIO()
    Image.new("RGB", (5000, 1000)).save(buffer, format="JPEG", exif=exif)

    result = sanitize_image(buffer.getvalue(), "image/jpeg")

    assert (result.width, result.height) == (819, MAX_LONG_EDGE)


@pytest.mark.parametrize(
    ("declared", "actual"),
    [("image/jpeg", "image/png"), ("image/png", "image/webp"), ("image/webp", "image/jpeg")],
)
def test_sanitize_image_refuses_a_real_type_that_differs_from_the_declared_one(declared, actual):
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(FIXTURES[actual](), declared)


def _gif_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, format="GIF")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "content",
    [
        b"not an image at all",
        b"\xff\xd8\xff\xe0" + b"\x00" * 64,  # JPEG magic, no image
        _gif_bytes(),
        b"",
    ],
)
def test_sanitize_image_refuses_corrupt_and_non_image_files(content):
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(content, "image/jpeg")


def test_sanitize_image_refuses_truncated_png():
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(_png_with_gps()[:-40], "image/png")


def test_sanitize_image_refuses_unsupported_declared_type():
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(_gif_bytes(), "image/gif")


def test_sanitize_image_refuses_animated_webp_and_png():
    frames = [Image.new("RGB", (8, 8), color) for color in ("red", "blue")]
    for pil_format, file_type in (("WEBP", "image/webp"), ("PNG", "image/png")):
        buffer = io.BytesIO()
        frames[0].save(buffer, format=pil_format, save_all=True, append_images=frames[1:])
        with pytest.raises(UnsupportedMediaTypeError):
            sanitize_image(buffer.getvalue(), file_type)


def test_sanitize_image_refuses_images_above_the_pixel_limit_before_decoding():
    side = int(MAX_IMAGE_PIXELS**0.5) + 1
    buffer = io.BytesIO()
    Image.new("L", (side, side)).save(buffer, format="PNG")
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(buffer.getvalue(), "image/png")


def test_sanitize_image_refuses_input_over_10_mb():
    with pytest.raises(MediaTooLargeError):
        sanitize_image(b"\xff" * (MAX_FILE_SIZE + 1), "image/jpeg")


# ---- signed upload expiry ----------------------------------------------------


def _fake_jwt(claims: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        raw = json.dumps(value).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(claims)}.c2lnbmF0dXJl"


def test_expires_at_comes_from_the_token_exp_claim():
    exp = ISSUED_AT + timedelta(hours=2, seconds=-1)
    token = _fake_jwt({"exp": int(exp.timestamp()), "url": "observation-media/x"})

    assert signed_upload_expires_at(token, ISSUED_AT) == exp


@pytest.mark.parametrize(
    "token",
    [
        _fake_jwt({"url": "observation-media/x"}),
    ],
)
def test_expires_at_falls_back_to_two_hours_when_exp_claim_is_absent(token):
    assert signed_upload_expires_at(token, ISSUED_AT) == ISSUED_AT + SIGNED_UPLOAD_FALLBACK_TTL


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "not-a-jwt",
        _fake_jwt({"exp": "soon"}),
        _fake_jwt({"exp": True}),
        _fake_jwt({"exp": None}),
        _fake_jwt({"exp": 1e100}),
        _fake_jwt({"exp": int(ISSUED_AT.timestamp())}),
        _fake_jwt({"exp": int((ISSUED_AT - timedelta(minutes=1)).timestamp())}),
    ],
)
def test_expires_at_rejects_missing_token_or_invalid_exp_claim(token):
    with pytest.raises(StorageError):
        signed_upload_expires_at(token, ISSUED_AT)


def test_expires_at_is_capped_at_the_24_hour_purge_window():
    token = _fake_jwt({"exp": int((ISSUED_AT + timedelta(days=7)).timestamp())})
    assert signed_upload_expires_at(token, ISSUED_AT) == ISSUED_AT + timedelta(hours=24)


def test_storage_path_never_contains_the_account_id():
    path = storage_path_for(MEDIA_ID)
    assert path == f"observations/{MEDIA_ID}"
    assert CONTRIBUTOR not in path


# ---- route fakes -------------------------------------------------------------


def _profile(account_uuid: str, *, consented: bool) -> dict[str, Any]:
    consent_time = "2026-11-02T08:00:00+00:00" if consented else None
    return {
        "uuid": account_uuid,
        "displayName": "Ana",
        "role": "contributor",
        "publicAttributionEnabled": True,
        "consentNoticeUuid": NOTICE if consented else None,
        "consentGivenAt": consent_time,
        "licenseAcceptedAt": consent_time,
        "archivedAt": None,
    }


class FakeDatabase:
    def __init__(self) -> None:
        self.profiles = {
            CONTRIBUTOR: _profile(CONTRIBUTOR, consented=True),
            OTHER: _profile(OTHER, consented=True),
            NEWCOMER: _profile(NEWCOMER, consented=False),
        }
        self.media: dict[str, dict[str, Any]] = {}
        self.audit_rows: list[dict[str, object]] = []
        self.calls: list[str] = []
        self.fail_media_insert = False

    def current_privacy_notice_uuid(self) -> str | None:
        return NOTICE

    def get_by_uuid(self, table: str, row_uuid: str, *, columns=None):
        assert table == "profile"
        row = self.profiles.get(row_uuid)
        return copy.deepcopy(row) if row else None

    def insert(self, table: str, row):
        self.calls.append(f"insert:{table}")
        if table == "audit_log":
            self.audit_rows.append(dict(row))
            return dict(row)
        assert table == "observation_media"
        if self.fail_media_insert:
            raise DatabaseError("insert failed")
        stored = {
            **row,
            "observationUuid": None,
            "attachedAt": None,
            "exifStrippedAt": None,
            "archivedAt": None,
        }
        self.media[row["uuid"]] = stored
        return copy.deepcopy(stored)

    @staticmethod
    def _matches(row: dict[str, Any], filters) -> bool:
        for item in filters:
            assert isinstance(item, QueryFilter)
            value = row.get(item.column)
            if item.operator == "eq" and value != item.value:
                return False
            if item.operator == "is" and value is not item.value:
                return False
        return True

    def get_one(self, table: str, *, filters, columns=None):
        assert table == "observation_media"
        for row in self.media.values():
            if self._matches(row, filters):
                if columns is None:
                    return copy.deepcopy(row)
                return {column: row.get(column) for column in columns}
        return None

    def update(self, table: str, values, *, filters):
        assert table == "observation_media"
        self.calls.append("update:observation_media")
        updated = []
        for row in self.media.values():
            if self._matches(row, filters):
                row.update(values)
                updated.append(copy.deepcopy(row))
        return updated


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.signed_paths: list[str] = []
        self.overwrites: list[tuple[str, bytes, str]] = []
        self.deleted: list[str] = []
        self.calls: list[str] = []
        self.token: str | None = _fake_jwt(
            {"exp": int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())}
        )
        self.fail_sign = False
        self.fail_overwrite = False
        self.too_large = False

    def create_signed_upload_url(self, path: str) -> SignedUploadUrl:
        self.calls.append("sign")
        if self.fail_sign:
            raise StorageError("sign failed")
        self.signed_paths.append(path)
        return SignedUploadUrl(
            signed_url=(
                "https://sentinel.supabase.co/storage/v1/object/upload/sign/"
                f"observation-media/{path}?token={self.token}"
            ),
            token=self.token,
            path=path,
        )

    def download_object(self, path: str) -> StorageObject:
        self.calls.append("download")
        if self.too_large:
            raise StorageObjectTooLargeError("too large")
        if path not in self.objects:
            raise StorageObjectNotFoundError("missing")
        return StorageObject(content=self.objects[path], content_type=None)

    def overwrite_object(self, path: str, content: bytes, *, content_type: str) -> None:
        self.calls.append("overwrite")
        if self.fail_overwrite:
            raise StorageError("overwrite failed")
        self.objects[path] = content
        self.overwrites.append((path, content, content_type))

    def delete_objects(self, paths) -> list[str]:
        self.calls.append("delete")
        for path in paths:
            self.objects.pop(path, None)
            self.deleted.append(path)
        return list(paths)


def _verifier(token: str) -> Session | None:
    accounts = {
        "contributor-token": CONTRIBUTOR,
        "other-token": OTHER,
        "newcomer-token": NEWCOMER,
    }
    account_uuid = accounts.get(token)
    return Session(access_token=token, account_uuid=account_uuid) if account_uuid else None


def _make_app():
    db, storage = FakeDatabase(), FakeStorage()
    app = create_app(Settings(), verifier=_verifier, db=db, storage=storage)
    return app.test_client(), db, storage


def _auth(token: str = "contributor-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _op_code(response) -> str:
    return response.get_json()["feedback"]["opCode"]


def _create_upload(client, file_type: str = "image/jpeg", file_size: int = 2048, token="contributor-token"):
    return client.post(
        "/v1/uploads",
        json={"fileType": file_type, "fileSize": file_size},
        headers=_auth(token),
    )


# ---- POST /v1/uploads --------------------------------------------------------


@pytest.mark.parametrize("file_type", ["image/jpeg", "image/png", "image/webp"])
def test_create_upload_inserts_unattached_media_and_returns_201_ticket(file_type):
    client, db, storage = _make_app()

    response = _create_upload(client, file_type=file_type, file_size=MAX_FILE_SIZE)

    assert response.status_code == 201
    assert _op_code(response) == OperationCode.UPLOAD_URL_ISSUED.value
    data = response.get_json()["data"]
    assert set(data) == {"mediaId", "uploadUrl", "storagePath", "expiresAt"}
    assert re.fullmatch(r"observations/[0-9a-f-]{36}", data["storagePath"])
    assert data["storagePath"] == f"observations/{data['mediaId']}"
    assert CONTRIBUTOR not in data["storagePath"]
    assert CONTRIBUTOR not in data["uploadUrl"]
    assert data["expiresAt"].endswith("Z")

    row = db.media[data["mediaId"]]
    assert row["storagePath"] == data["storagePath"]
    assert row["fileType"] == file_type
    assert row["fileSize"] == MAX_FILE_SIZE
    assert row["createdBy"] == CONTRIBUTOR
    assert row["observationUuid"] is None
    assert row["exifStrippedAt"] is None
    assert storage.signed_paths == [data["storagePath"]]
    assert db.audit_rows == [
        {
            "action": AuditAction.UPLOAD_URL_ISSUED.value,
            "entityType": "observation_media",
            "entityUuid": data["mediaId"],
            "createdBy": CONTRIBUTOR,
        }
    ]


def test_create_upload_reports_the_token_expiry_and_falls_back_to_two_hours():
    client, _, storage = _make_app()
    exp = (datetime.now(timezone.utc) + timedelta(minutes=90)).replace(microsecond=0)
    storage.token = _fake_jwt({"exp": int(exp.timestamp())})
    with_exp = _create_upload(client).get_json()["data"]

    storage.token = _fake_jwt({"url": "observation-media/x"})
    before = datetime.now(timezone.utc)
    without_exp = _create_upload(client).get_json()["data"]
    after = datetime.now(timezone.utc)

    reported = datetime.fromisoformat(with_exp["expiresAt"].replace("Z", "+00:00"))
    assert reported == exp
    fallback = datetime.fromisoformat(without_exp["expiresAt"].replace("Z", "+00:00"))
    assert before + SIGNED_UPLOAD_FALLBACK_TTL - timedelta(seconds=1) <= fallback
    assert fallback <= after + SIGNED_UPLOAD_FALLBACK_TTL


def test_create_upload_uses_a_fresh_server_generated_id_per_request():
    client, db, _ = _make_app()
    first = _create_upload(client).get_json()["data"]["mediaId"]
    second = _create_upload(client).get_json()["data"]["mediaId"]
    assert first != second
    assert set(db.media) == {first, second}


def test_create_upload_inserts_the_row_before_signing():
    client, db, storage = _make_app()
    storage.fail_sign = True

    response = _create_upload(client)

    assert response.status_code == 503
    assert _op_code(response) == OperationCode.SERVICE_UNAVAILABLE.value
    assert len(db.media) == 1  # left for the 24-hour Retention Purge
    assert db.audit_rows == []


def test_create_upload_does_not_sign_when_the_insert_fails():
    client, db, storage = _make_app()
    db.fail_media_insert = True

    response = _create_upload(client)

    assert response.status_code == 503
    assert storage.calls == []


@pytest.mark.parametrize("file_size", [MAX_FILE_SIZE + 1, 50 * 1024 * 1024])
def test_create_upload_refuses_files_over_10_mb_with_413(file_size):
    client, db, storage = _make_app()

    response = _create_upload(client, file_size=file_size)

    assert response.status_code == 413
    assert _op_code(response) == OperationCode.PAYLOAD_TOO_LARGE.value
    assert db.media == {} and storage.calls == []


@pytest.mark.parametrize("file_type", ["image/gif", "image/heic", "application/pdf", "image/svg+xml", ""])
def test_create_upload_refuses_unsupported_types_with_415(file_type):
    client, db, _ = _make_app()

    response = _create_upload(client, file_type=file_type)

    assert response.status_code == 415
    assert _op_code(response) == OperationCode.UNSUPPORTED_MEDIA_TYPE.value
    assert db.media == {}


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {"fileType": "image/jpeg"},
        {"fileSize": 10},
        {"fileType": "image/jpeg", "fileSize": 10, "storagePath": "x"},
        {"fileType": "image/jpeg", "fileSize": 0},
        {"fileType": "image/jpeg", "fileSize": -1},
        {"fileType": "image/jpeg", "fileSize": True},
        {"fileType": "image/jpeg", "fileSize": 10.5},
        {"fileType": "image/jpeg", "fileSize": "10"},
        {"fileType": 7, "fileSize": 10},
    ],
)
def test_create_upload_refuses_invalid_bodies_with_400(body):
    client, db, _ = _make_app()

    response = client.post("/v1/uploads", json=body, headers=_auth())

    assert response.status_code == 400
    assert _op_code(response) == OperationCode.VALIDATION_ERROR.value
    assert db.media == {}


def test_create_upload_accepts_mixed_case_mime_type():
    client, db, _ = _make_app()

    response = _create_upload(client, file_type="Image/JPEG")

    assert response.status_code == 201
    assert next(iter(db.media.values()))["fileType"] == "image/jpeg"


def test_create_upload_requires_a_session():
    client, db, _ = _make_app()

    response = client.post("/v1/uploads", json={"fileType": "image/jpeg", "fileSize": 10})

    assert response.status_code == 401
    assert db.media == {}


def test_create_upload_requires_current_consent():
    client, db, storage = _make_app()

    response = _create_upload(client, token="newcomer-token")

    assert response.status_code == 403
    assert _op_code(response) == OperationCode.CONSENT_REQUIRED.value
    assert db.media == {} and storage.calls == []


# ---- POST /v1/uploads/{uuid}/complete ----------------------------------------


def _uploaded(client, storage, file_type: str = "image/jpeg") -> dict[str, Any]:
    ticket = _create_upload(client, file_type=file_type).get_json()["data"]
    storage.objects[ticket["storagePath"]] = FIXTURES[file_type]()
    return ticket


@pytest.mark.parametrize(
    ("file_type", "pil_format"),
    [("image/jpeg", "JPEG"), ("image/png", "PNG"), ("image/webp", "WEBP")],
)
def test_complete_upload_strips_overwrites_then_stamps(file_type, pil_format):
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage, file_type)
    db.calls.clear()
    storage.calls.clear()

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.UPLOAD_COMPLETED.value
    data = response.get_json()["data"]
    path, content, content_type = storage.overwrites[0]
    assert path == ticket["storagePath"]
    assert content_type == file_type
    _assert_no_metadata(content, pil_format)
    row = db.media[ticket["mediaId"]]
    assert row["exifStrippedAt"] is not None
    assert row["fileSize"] == len(content)
    assert data == {
        "mediaId": ticket["mediaId"],
        "storagePath": ticket["storagePath"],
        "fileType": file_type,
        "fileSize": len(content),
        "exifStrippedAt": row["exifStrippedAt"],
    }
    # Overwrite happens before the row is stamped.
    assert storage.calls == ["download", "overwrite"]
    assert db.calls == ["update:observation_media", "insert:audit_log"]
    assert db.audit_rows[-1] == {
        "action": AuditAction.MEDIA_EXIF_STRIPPED.value,
        "entityType": "observation_media",
        "entityUuid": ticket["mediaId"],
        "createdBy": CONTRIBUTOR,
    }


def test_complete_upload_is_idempotent_once_stripped():
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage)
    first = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())
    storage.calls.clear()
    audit_count = len(db.audit_rows)

    second = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert second.status_code == 200
    assert second.get_json()["data"] == first.get_json()["data"]
    assert storage.calls == []
    assert len(db.audit_rows) == audit_count


def test_complete_upload_does_not_stamp_when_the_overwrite_fails():
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage)
    storage.fail_overwrite = True

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 503
    assert db.media[ticket["mediaId"]]["exifStrippedAt"] is None


def test_complete_upload_before_the_object_exists_is_409_media_not_ready():
    client, db, _ = _make_app()
    ticket = _create_upload(client).get_json()["data"]

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 409
    assert _op_code(response) == OperationCode.MEDIA_NOT_READY.value
    assert db.media[ticket["mediaId"]]["exifStrippedAt"] is None


@pytest.mark.parametrize("media_id", [MEDIA_ID, "not-a-uuid"])
def test_complete_upload_for_unknown_ids_is_404(media_id):
    client, _, _ = _make_app()

    response = client.post(f"/v1/uploads/{media_id}/complete", headers=_auth())

    assert response.status_code == 404
    assert _op_code(response) == OperationCode.NOT_FOUND.value


def test_complete_upload_hides_other_contributors_uploads_with_404():
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage)
    storage.calls.clear()

    response = client.post(
        f"/v1/uploads/{ticket['mediaId']}/complete",
        headers=_auth("other-token"),
    )

    assert response.status_code == 404
    assert storage.calls == []
    assert db.media[ticket["mediaId"]]["exifStrippedAt"] is None


def test_complete_upload_refuses_a_type_mismatch_and_deletes_the_object():
    client, db, storage = _make_app()
    ticket = _create_upload(client, file_type="image/jpeg").get_json()["data"]
    storage.objects[ticket["storagePath"]] = _png_with_gps()

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 415
    assert _op_code(response) == OperationCode.UNSUPPORTED_MEDIA_TYPE.value
    assert storage.deleted == [ticket["storagePath"]]
    assert storage.overwrites == []
    assert db.media[ticket["mediaId"]]["exifStrippedAt"] is None


def test_complete_upload_refuses_an_actual_size_over_10_mb_and_deletes_the_object():
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage)
    storage.too_large = True

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 413
    assert _op_code(response) == OperationCode.PAYLOAD_TOO_LARGE.value
    assert storage.deleted == [ticket["storagePath"]]
    assert db.media[ticket["mediaId"]]["exifStrippedAt"] is None


def test_complete_upload_requires_current_consent():
    client, db, storage = _make_app()
    ticket = _uploaded(client, storage)
    db.profiles[CONTRIBUTOR] = _profile(CONTRIBUTOR, consented=False)
    storage.calls.clear()

    response = client.post(f"/v1/uploads/{ticket['mediaId']}/complete", headers=_auth())

    assert response.status_code == 403
    assert _op_code(response) == OperationCode.CONSENT_REQUIRED.value
    assert storage.calls == []


# ---- Storage adapter guarantees ----------------------------------------------

STORAGE_SETTINGS = Settings(
    supabase_url="https://sentinel.supabase.co",
    supabase_service_role_key="sb_secret_test",
    storage_bucket="observation-media",
)


def _storage(handler) -> SupabaseStorage:
    return SupabaseStorage(settings=STORAGE_SETTINGS, transport=httpx.MockTransport(handler))


def test_signed_upload_request_never_enables_upsert():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"url": "/object/upload/sign/x?token=t", "token": "t"})

    _storage(handler).create_signed_upload_url(f"observations/{MEDIA_ID}")

    assert len(seen) == 1
    assert "x-upsert" not in seen[0].headers
    assert json.loads(seen[0].content) == {}


def test_signed_read_urls_are_refused_before_exif_stripping_without_any_request():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"signedURL": "/object/sign/x?token=t"})

    storage = _storage(handler)
    path = f"observations/{MEDIA_ID}"
    for unstripped in (None, "", "   "):
        with pytest.raises(ValueError, match="exif_stripped_at"):
            storage.create_signed_read_url(path, exif_stripped_at=unstripped)
        with pytest.raises(ValueError, match="exif_stripped_at"):
            storage.create_signed_read_urls([(path, unstripped)])
    assert seen == []


def test_download_over_10_mb_raises_storage_object_too_large():
    storage = _storage(
        lambda request: httpx.Response(200, content=b"x" * (MAX_OBJECT_BYTES + 1))
    )
    with pytest.raises(StorageObjectTooLargeError):
        storage.download_object(f"observations/{MEDIA_ID}")
