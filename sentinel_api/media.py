"""Signed photo uploads and server-side metadata stripping (ADR-0002, issue #8).

``POST /v1/uploads`` creates an unattached ``observation_media`` row and a
short-lived signed upload URL. The client uploads the photo straight to the
private bucket, then calls ``POST /v1/uploads/{mediaId}/complete``. That call
(and Observation attach, which reuses ``process_uploaded_media``) downloads the
object, checks its real type and size from the bytes, re-encodes it without
any metadata, overwrites the object, and stamps ``exif_stripped_at``. Signed
read URLs are never issued before that stamp.
"""

from __future__ import annotations

import io
import logging
import struct
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import jwt
from PIL import Image, ImageOps, UnidentifiedImageError

from sentinel_api.audit import (
    AuditAction,
    AuditDatabase,
    AuditEntityType,
    record_audit_event,
)
from sentinel_api.auth import AuthenticatedUser
from sentinel_api.database import QueryFilter
from sentinel_api.errors import ValidationError
from sentinel_api.storage import (
    MAX_OBJECT_BYTES,
    SignedUploadUrl,
    StorageError,
    StorageObject,
    StorageObjectNotFoundError,
    StorageObjectTooLargeError,
)

_LOGGER = logging.getLogger(__name__)

MEDIA_TABLE = "observation_media"
STORAGE_PATH_PREFIX = "observations"
MAX_FILE_SIZE = MAX_OBJECT_BYTES  # 10 MB, observation_media.file_size check
ALLOWED_FILE_TYPES: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp")

# Supabase documents signed upload URLs as valid for 2 hours. The real expiry
# is read from the token's ``exp`` claim; this is only the fallback.
SIGNED_UPLOAD_FALLBACK_TTL = timedelta(hours=2)
# Unattached uploads are purged after 24 hours, so no expiry can be later.
MAX_SIGNED_UPLOAD_TTL = timedelta(hours=24)

# Refuse images above this many pixels before decoding them (decompression
# bombs). 40 MP covers current phone cameras.
MAX_IMAGE_PIXELS = 40_000_000
# Every stored photo is shrunk to at most this long edge (aspect ratio kept,
# never enlarged) so that stripping fits the 10-second function limit.
MAX_LONG_EDGE = 4096
JPEG_QUALITY = 90
WEBP_QUALITY = 90
# Encoder effort is tuned for the 10-second function limit. Measured on
# 24 MP lossy and 12 MP lossless WebP: libwebp's default effort (method 4)
# takes 6-14 s lossy and ~31 s lossless; these settings keep output size
# within a few percent (lossy) or ~17% (lossless) at a fraction of the time.
WEBP_LOSSY_METHOD = 2
WEBP_LOSSLESS_EFFORT = {"quality": 0, "method": 0}

_PIL_FORMAT_FOR_TYPE: Mapping[str, str] = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
_UPLOAD_FIELDS = frozenset({"fileType", "fileSize"})
_MEDIA_COLUMNS: tuple[str, ...] = (
    "uuid",
    "storagePath",
    "fileType",
    "fileSize",
    "exifStrippedAt",
)
# Image.info keys that carry metadata and must never survive stripping.
_METADATA_INFO_KEYS = frozenset(
    {
        "exif",
        "xmp",
        "XML:com.adobe.xmp",
        "icc_profile",
        "comment",
        "photoshop",
        "adobe",
        "adobe_transform",
        "mp",
        "mpoffset",
    }
)


class UnsupportedMediaTypeError(Exception):
    """The file is not a supported, readable, single-frame JPEG/PNG/WebP image."""


class MediaTooLargeError(Exception):
    """The declared or actual file size is above the 10 MB cap."""


class MediaNotFoundError(Exception):
    """No upload with this id belongs to the caller."""


class MediaNotUploadedError(Exception):
    """The upload row exists but the client has not uploaded the object yet."""


class StripVerificationError(Exception):
    """Re-encoded output still carried metadata; the media is never stamped."""


class MediaDatabase(AuditDatabase, Protocol):
    def get_one(
        self,
        table: str,
        *,
        filters: Any,
        columns: Any = None,
    ) -> dict[str, object] | None: ...

    def update(
        self,
        table: str,
        values: Mapping[str, object],
        *,
        filters: Any,
    ) -> list[dict[str, object]]: ...


class MediaStorage(Protocol):
    def create_signed_upload_url(self, path: str) -> SignedUploadUrl: ...

    def download_object(self, path: str) -> StorageObject: ...

    def overwrite_object(self, path: str, content: bytes, *, content_type: str) -> None: ...

    def delete_objects(self, paths: Any) -> list[str]: ...


@dataclass(frozen=True)
class UploadRequest:
    file_type: str
    file_size: int


@dataclass(frozen=True)
class SanitizedImage:
    content: bytes
    file_type: str
    width: int
    height: int


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ---- POST /v1/uploads ------------------------------------------------------


def parse_upload_request(body: object) -> UploadRequest:
    """Validate a ``POST /v1/uploads`` body. Both fields are required."""
    if not isinstance(body, dict):
        raise ValidationError("request body must be a JSON object")
    if set(body) != _UPLOAD_FIELDS:
        raise ValidationError("request body must contain exactly fileType and fileSize")

    file_type = body["fileType"]
    file_size = body["fileSize"]
    if not isinstance(file_type, str):
        raise ValidationError("fileType must be a string")
    if isinstance(file_size, bool) or not isinstance(file_size, int):
        raise ValidationError("fileSize must be an integer")

    normalized_type = file_type.lower()
    if normalized_type not in ALLOWED_FILE_TYPES:
        raise UnsupportedMediaTypeError
    if file_size < 1:
        raise ValidationError("fileSize must be at least 1 byte")
    if file_size > MAX_FILE_SIZE:
        raise MediaTooLargeError
    return UploadRequest(file_type=normalized_type, file_size=file_size)


def storage_path_for(media_uuid: str) -> str:
    """Storage path for a media item. Never contains the uploader's id."""
    return f"{STORAGE_PATH_PREFIX}/{UUID(media_uuid)}"


def signed_upload_expires_at(token: str | None, issued_at: datetime) -> datetime:
    """Expiry of a signed upload URL, from its token's ``exp`` claim.

    The token comes straight from Supabase Storage over TLS; its signature is
    not checked because the value is only reported back to the client. The
    documented 2-hour lifetime is used only when a valid token has no ``exp``.
    """
    fallback = issued_at + SIGNED_UPLOAD_FALLBACK_TTL
    if not token:
        raise StorageError("Supabase Storage returned an upload URL without a token")
    try:
        claims = jwt.decode(
            token,
            options={
                "verify_signature": False,
                "verify_exp": False,
                "verify_nbf": False,
                "verify_iat": False,
                "verify_aud": False,
                "verify_iss": False,
            },
        )
    except jwt.PyJWTError as error:
        raise StorageError("Supabase Storage returned an invalid upload token") from error
    if "exp" not in claims:
        return fallback
    exp = claims["exp"]
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise StorageError("Supabase Storage returned an invalid upload expiration")
    try:
        expires_at = datetime.fromtimestamp(exp, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as error:
        raise StorageError("Supabase Storage returned an invalid upload expiration") from error
    if expires_at <= issued_at:
        raise StorageError("Supabase Storage returned an expired upload token")
    return min(expires_at, issued_at + MAX_SIGNED_UPLOAD_TTL)


def _token_from_signed_url(signed: SignedUploadUrl) -> str | None:
    if signed.token:
        return signed.token
    values = parse_qs(urlsplit(signed.signed_url).query).get("token")
    return values[0] if values else None


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def issue_upload(
    db: MediaDatabase,
    storage: MediaStorage,
    user: AuthenticatedUser,
    request: UploadRequest,
    *,
    now: Callable[[], datetime] = _utc_now,
    new_uuid: Callable[[], object] = uuid4,
) -> dict[str, object]:
    """Create an unattached media row and a signed upload URL for it.

    The row is inserted before signing: if signing fails, the row is removed by
    the 24-hour Retention Purge. Signing first could leave a Storage object
    that no row points to, which the purge would never find.
    """
    media_uuid = str(UUID(str(new_uuid())))
    path = storage_path_for(media_uuid)
    db.insert(
        MEDIA_TABLE,
        {
            "uuid": media_uuid,
            "storagePath": path,
            "fileType": request.file_type,
            "fileSize": request.file_size,
            "createdBy": user.account_uuid,
        },
    )
    issued_at = now()
    signed = storage.create_signed_upload_url(path)
    expires_at = signed_upload_expires_at(_token_from_signed_url(signed), issued_at)
    record_audit_event(
        db,
        actor=user.account_uuid,
        action=AuditAction.UPLOAD_URL_ISSUED,
        entity_type=AuditEntityType.OBSERVATION_MEDIA,
        entity_uuid=media_uuid,
    )
    return {
        "mediaId": media_uuid,
        "uploadUrl": signed.signed_url,
        "storagePath": path,
        "expiresAt": _format_timestamp(expires_at),
    }


# ---- Metadata stripping ----------------------------------------------------


def _is_lossless_webp(content: bytes) -> bool:
    """True when the WebP bitstream is VP8L (lossless) rather than VP8 (lossy)."""
    if len(content) < 12 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return False
    offset = 12
    while offset + 8 <= len(content):
        fourcc = content[offset : offset + 4]
        (size,) = struct.unpack("<I", content[offset + 4 : offset + 8])
        if fourcc == b"VP8L":
            return True
        if fourcc == b"VP8 ":
            return False
        offset += 8 + size + (size & 1)
    return False


def _apply_orientation(image: Image.Image) -> Image.Image:
    """Rotate pixels per EXIF orientation; unreadable EXIF leaves them as-is."""
    try:
        return ImageOps.exif_transpose(image)
    except (SyntaxError, ValueError, TypeError, KeyError, OSError, struct.error):
        return image.copy()


def _limit_long_edge(image: Image.Image) -> Image.Image:
    """Shrink so the long edge is at most ``MAX_LONG_EDGE``; never enlarge."""
    if max(image.size) <= MAX_LONG_EDGE:
        return image
    resized = image.copy()
    resized.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE), Image.Resampling.LANCZOS)
    return resized


def _clean_copy(image: Image.Image, pil_format: str) -> tuple[Image.Image, dict[str, object]]:
    """Pixel copy with no metadata, in a mode the target encoder accepts."""
    transparency = image.info.get("transparency")
    if pil_format == "JPEG":
        target = image if image.mode in {"L", "RGB", "CMYK"} else image.convert("RGB")
    elif pil_format == "WEBP":
        if image.mode in {"RGB", "RGBA"}:
            target = image
        elif "A" in image.getbands() or transparency is not None:
            target = image.convert("RGBA")
        else:
            target = image.convert("RGB")
    else:
        target = image
    clean = target.copy()
    clean.info = {}
    save_options: dict[str, object] = {}
    if pil_format == "PNG" and transparency is not None and clean.mode in {"1", "L", "P", "RGB"}:
        save_options["transparency"] = transparency
    return clean, save_options


def _encode(image: Image.Image, pil_format: str, *, lossless_webp: bool) -> bytes:
    clean, options = _clean_copy(image, pil_format)
    buffer = io.BytesIO()
    if pil_format == "JPEG":
        clean.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    elif pil_format == "PNG":
        clean.save(buffer, format="PNG", **options)
    elif lossless_webp:
        clean.save(buffer, format="WEBP", lossless=True, **WEBP_LOSSLESS_EFFORT)
    else:
        clean.save(buffer, format="WEBP", quality=WEBP_QUALITY, method=WEBP_LOSSY_METHOD)
    return buffer.getvalue()


def _verify_stripped(content: bytes, pil_format: str) -> None:
    with Image.open(io.BytesIO(content), formats=(pil_format,)) as check:
        check.load()
        leftover = _METADATA_INFO_KEYS.intersection(check.info)
        text_chunks = getattr(check, "text", None) if pil_format == "PNG" else None
        if leftover or len(check.getexif()) > 0 or text_chunks:
            raise StripVerificationError("re-encoded image still carries metadata")


def sanitize_image(content: bytes, declared_type: str) -> SanitizedImage:
    """Re-encode an image with no metadata (EXIF, GPS, XMP, ICC, IPTC, text).

    The real format is read from the bytes and must match ``declared_type``.
    Orientation is applied to the pixels so no EXIF orientation is needed, and
    the long edge is shrunk to at most ``MAX_LONG_EDGE`` pixels.
    """
    pil_format = _PIL_FORMAT_FOR_TYPE.get(declared_type)
    if pil_format is None or not content:
        raise UnsupportedMediaTypeError
    if len(content) > MAX_FILE_SIZE:
        raise MediaTooLargeError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=(pil_format,)) as probe:
                if probe.width * probe.height > MAX_IMAGE_PIXELS:
                    raise UnsupportedMediaTypeError
                # Animated PNG/WebP are refused. Multi-picture JPEGs (MPO, common
                # on phones) keep only their primary image.
                if pil_format != "JPEG" and getattr(probe, "n_frames", 1) != 1:
                    raise UnsupportedMediaTypeError
                probe.verify()
            with Image.open(io.BytesIO(content), formats=(pil_format,)) as image:
                image.load()
                oriented = _limit_long_edge(_apply_orientation(image))
                width, height = oriented.size
                output = _encode(
                    oriented,
                    pil_format,
                    lossless_webp=pil_format == "WEBP" and _is_lossless_webp(content),
                )
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        ValueError,
        EOFError,
        struct.error,
    ) as error:
        raise UnsupportedMediaTypeError from error

    if len(output) > MAX_FILE_SIZE:
        raise MediaTooLargeError
    _verify_stripped(output, pil_format)
    return SanitizedImage(
        content=output,
        file_type=declared_type,
        width=width,
        height=height,
    )


# ---- POST /v1/uploads/{mediaId}/complete -----------------------------------


def _parse_media_uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise MediaNotFoundError from error


def _media_payload(row: Mapping[str, object]) -> dict[str, object]:
    stripped_at = row.get("exifStrippedAt")
    if isinstance(stripped_at, datetime):
        stripped_at = _format_timestamp(stripped_at)
    return {
        "mediaId": row.get("uuid"),
        "storagePath": row.get("storagePath"),
        "fileType": row.get("fileType"),
        "fileSize": row.get("fileSize"),
        "exifStrippedAt": stripped_at,
    }


def _discard_object(storage: MediaStorage, path: str) -> None:
    """Delete bytes that failed checks; the row is left for the Retention Purge."""
    try:
        storage.delete_objects([path])
    except StorageError:
        _LOGGER.warning("Could not delete a rejected upload; Retention Purge will remove it")


def process_uploaded_media(
    db: MediaDatabase,
    storage: MediaStorage,
    media_uuid: str,
    account_uuid: str,
    *,
    now: Callable[[], datetime] = _utc_now,
) -> dict[str, object]:
    """Strip one uploaded photo and stamp ``exif_stripped_at``.

    Idempotent: media that is already stripped is returned unchanged. The
    object is overwritten before the row is stamped, so a failed overwrite
    never leaves unstripped bytes marked as stripped. Observation attach
    (issue #9) can call this for media that is not yet stripped.
    """
    clean_uuid = _parse_media_uuid(media_uuid)
    row = db.get_one(
        MEDIA_TABLE,
        filters=[
            QueryFilter(column="uuid", operator="eq", value=clean_uuid),
            QueryFilter(column="createdBy", operator="eq", value=account_uuid),
            QueryFilter(column="archivedAt", operator="is", value=None),
        ],
        columns=_MEDIA_COLUMNS,
    )
    if row is None:
        raise MediaNotFoundError
    if row.get("exifStrippedAt"):
        return _media_payload(row)

    path = str(row["storagePath"])
    file_type = str(row["fileType"])
    try:
        stored = storage.download_object(path)
    except StorageObjectNotFoundError as error:
        raise MediaNotUploadedError from error
    except StorageObjectTooLargeError as error:
        _discard_object(storage, path)
        raise MediaTooLargeError from error

    try:
        sanitized = sanitize_image(stored.content, file_type)
    except (UnsupportedMediaTypeError, MediaTooLargeError):
        _discard_object(storage, path)
        raise

    storage.overwrite_object(path, sanitized.content, content_type=sanitized.file_type)
    stripped_at = _format_timestamp(now())
    updated = db.update(
        MEDIA_TABLE,
        {"exifStrippedAt": stripped_at, "fileSize": len(sanitized.content)},
        filters=[
            QueryFilter(column="uuid", operator="eq", value=clean_uuid),
            QueryFilter(column="exifStrippedAt", operator="is", value=None),
        ],
    )
    if not updated:
        # A concurrent call stamped it first; report the stored state.
        current = db.get_one(
            MEDIA_TABLE,
            filters=[QueryFilter(column="uuid", operator="eq", value=clean_uuid)],
            columns=_MEDIA_COLUMNS,
        )
        if current is None:
            raise MediaNotFoundError
        return _media_payload(current)

    record_audit_event(
        db,
        actor=account_uuid,
        action=AuditAction.MEDIA_EXIF_STRIPPED,
        entity_type=AuditEntityType.OBSERVATION_MEDIA,
        entity_uuid=clean_uuid,
    )
    return _media_payload(updated[0])


__all__ = [
    "ALLOWED_FILE_TYPES",
    "MAX_FILE_SIZE",
    "MediaNotFoundError",
    "MediaNotUploadedError",
    "MediaTooLargeError",
    "SanitizedImage",
    "StripVerificationError",
    "UnsupportedMediaTypeError",
    "UploadRequest",
    "issue_upload",
    "parse_upload_request",
    "process_uploaded_media",
    "sanitize_image",
    "signed_upload_expires_at",
    "storage_path_for",
]
