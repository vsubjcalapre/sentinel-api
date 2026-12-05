from __future__ import annotations

import io
import os
from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, request
from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import request_session, require_roles
from sentinel_api.database import DatabaseError
from sentinel_api.errors import AccessDenied, RequestConflict, ResourceNotFound, ServiceUnavailable
from sentinel_api.features.common import (
    database,
    parse_uuid,
    request_object,
    success,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.supabase_client import get_supabase
from sentinel_api.table_registry import REVIEW_STAFF, SIGNED_IN
from storage3.types import CreateSignedUploadUrlOptions

blueprint = Blueprint("media", __name__, url_prefix="/api")
MAX_MEDIA_SIZE = 10 * 1024 * 1024
FILE_TYPES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


def _bucket():
    name = os.environ.get("SUPABASE_MEDIA_BUCKET", "").strip()
    if not name:
        raise ServiceUnavailable
    try:
        return get_supabase(require_server_key=True).storage.from_(name)
    except ValueError as error:
        raise ServiceUnavailable from error
    except Exception as error:
        raise DatabaseError("Supabase Storage is unavailable") from error


def _media(media_uuid: str) -> dict[str, object]:
    rows = database().read_rows(
        "observation_media",
        filters=(("eq", "uuid", media_uuid), ("is_", "archived_at", "null")),
        limit=1,
        columns="uuid,observation_uuid,storage_path,file_type,file_size,caption,"
        "exif_stripped_at,attached_at,created_by",
    )
    if not rows:
        raise ResourceNotFound
    return rows[0]


def _storage_call(callable_obj, *args: Any, **kwargs: Any):
    try:
        return callable_obj(*args, **kwargs)
    except Exception as error:
        raise DatabaseError("Supabase Storage request failed") from error


@blueprint.post("/media/upload-url")
@require_roles(*SIGNED_IN, consent_required=True)
def upload_url():
    session = request_session()
    body = request_object()
    expected = {"uuid", "file_type", "file_size", "caption"}
    if set(body) - expected or not {"uuid", "file_type", "file_size"} <= set(body):
        raise BadRequest("uuid, file_type, and file_size are required.")
    media_uuid = parse_uuid(body["uuid"], "uuid")
    file_type = body["file_type"]
    file_size = body["file_size"]
    if file_type not in FILE_TYPES:
        raise BadRequest("file_type must be JPEG, PNG, or WebP.")
    if not isinstance(file_size, int) or not 1 <= file_size <= MAX_MEDIA_SIZE:
        raise BadRequest("file_size must be between 1 byte and 10 MB.")
    caption = body.get("caption")
    if caption is not None and (
        not isinstance(caption, str) or len(caption) > 500
    ):
        raise BadRequest("caption must be at most 500 characters.")

    path = f"observations/{media_uuid}"
    existing = database().call_rpc(
        "register_media_upload",
        {
            "p_uuid": media_uuid,
            "p_account": session.account_uuid,
            "p_file_type": file_type,
            "p_file_size": file_size,
            "p_caption": caption,
        },
    )
    if isinstance(existing, list) and len(existing) == 1:
        existing = existing[0]
    if not isinstance(existing, dict):
        raise RuntimeError("The media registration function returned an invalid result.")
    if existing.get("error") == "forbidden":
        raise AccessDenied
    if existing.get("error") == "conflict":
        raise RequestConflict
    if existing.get("ready") is True:
        raise RequestConflict
    signed = _storage_call(
        _bucket().create_signed_upload_url,
        path,
        CreateSignedUploadUrlOptions(upsert="true"),
    )
    signed_data = signed if isinstance(signed, dict) else {}
    signed_url = signed_data.get("signed_url") or signed_data.get("signedUrl")
    token = signed_data.get("token")
    if not isinstance(signed_url, str) or not isinstance(token, str):
        raise DatabaseError("Supabase Storage returned an invalid upload URL.")
    return success(
        {
            "uuid": media_uuid,
            "path": path,
            "signed_url": signed_url,
            "token": token,
            "expires_in": 7200,
        },
        OperationCode.MEDIA_UPLOAD_READY,
        201,
    )


@blueprint.post("/media/<media_uuid>/complete")
@require_roles(*SIGNED_IN, consent_required=True)
def complete_upload(media_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(media_uuid, "media_uuid")
    row = _media(row_uuid)
    if row.get("created_by") != session.account_uuid:
        raise AccessDenied
    if row.get("exif_stripped_at"):
        return success({"uuid": row_uuid, "ready": True}, OperationCode.MEDIA_ATTACHED)

    bucket = _bucket()
    data = _storage_call(bucket.download, str(row["storage_path"]))
    if not isinstance(data, bytes) or len(data) > MAX_MEDIA_SIZE:
        raise BadRequest("The uploaded file exceeds the 10 MB limit.")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
    ) as error:
        raise BadRequest("The uploaded file is not a supported image.") from error
    expected_format = FILE_TYPES.get(str(row.get("file_type")))
    if image.format != expected_format:
        raise BadRequest("The uploaded image format does not match file_type.")
    output = io.BytesIO()
    save_options = {"format": expected_format}
    if expected_format in {"JPEG", "WEBP"}:
        save_options["exif"] = b""
    if expected_format == "JPEG" and image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    try:
        image.save(output, **save_options)
    except OSError as error:
        raise BadRequest("The uploaded image could not be sanitized.") from error
    clean_image = output.getvalue()
    if len(clean_image) > MAX_MEDIA_SIZE:
        raise BadRequest("The sanitized image exceeds the 10 MB limit.")
    _storage_call(
        bucket.upload,
        str(row["storage_path"]),
        clean_image,
        {"content-type": str(row["file_type"]), "upsert": "true"},
    )
    updated = database().update_rows(
        "observation_media",
        {
            "exif_stripped_at": datetime.now(timezone.utc).isoformat(),
            "file_size": len(clean_image),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        filters=(("eq", "uuid", row_uuid), ("eq", "created_by", session.account_uuid)),
    )
    if not updated:
        raise ResourceNotFound
    return success({"uuid": row_uuid, "ready": True}, OperationCode.MEDIA_ATTACHED)


@blueprint.post("/media/<media_uuid>/attach")
@require_roles(*SIGNED_IN, consent_required=True)
def attach_media(media_uuid: str):
    session = request_session()
    body = request_object()
    if set(body) != {"observation_uuid"}:
        raise BadRequest("observation_uuid is required.")
    media_uuid = parse_uuid(media_uuid, "media_uuid")
    observation_uuid = parse_uuid(body["observation_uuid"], "observation_uuid")
    media = _media(media_uuid)
    if media.get("created_by") != session.account_uuid:
        raise AccessDenied
    if not media.get("exif_stripped_at"):
        raise RequestConflict
    observation = database().read_rows(
        "observation",
        filters=(
            ("eq", "uuid", observation_uuid),
            ("eq", "created_by", session.account_uuid),
            ("is_", "archived_at", "null"),
        ),
        limit=1,
        columns="uuid",
    )
    if not observation:
        raise ResourceNotFound
    if media.get("observation_uuid") == observation_uuid:
        return success({"uuid": media_uuid, "observation_uuid": observation_uuid}, OperationCode.MEDIA_ATTACHED)
    if media.get("observation_uuid") is not None:
        raise RequestConflict
    updated = database().update_rows(
        "observation_media",
        {
            "observation_uuid": observation_uuid,
            "attached_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        filters=(
            ("eq", "uuid", media_uuid),
            ("eq", "created_by", session.account_uuid),
            ("is_", "observation_uuid", "null"),
        ),
    )
    if not updated:
        raise RequestConflict
    return success(
        {"uuid": media_uuid, "observation_uuid": observation_uuid},
        OperationCode.MEDIA_ATTACHED,
    )


@blueprint.get("/observations/<observation_uuid>/media")
def observation_media(observation_uuid: str):
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    observations = database().read_rows(
        "observation",
        filters=(("eq", "uuid", row_uuid), ("is_", "archived_at", "null")),
        limit=1,
        columns="uuid,created_by,status",
    )
    if not observations:
        raise ResourceNotFound
    observation = observations[0]
    authorization = request.headers.get("Authorization")
    if observation.get("status") != "approved":
        if not authorization:
            raise ResourceNotFound
        session = request_session()
        if session.role not in REVIEW_STAFF and observation.get("created_by") != session.account_uuid:
            raise ResourceNotFound

    rows = database().read_rows(
        "observation_media",
        filters=(
            ("eq", "observation_uuid", row_uuid),
            ("is_", "archived_at", "null"),
        ),
        limit=100,
        columns="uuid,storage_path,file_type,caption,exif_stripped_at",
    )
    bucket = _bucket()
    media = []
    for row in rows:
        if not row.get("exif_stripped_at"):
            continue
        signed = _storage_call(bucket.create_signed_url, str(row["storage_path"]), 300)
        signed_data = signed if isinstance(signed, dict) else {}
        url = signed_data.get("signedURL") or signed_data.get("signedUrl")
        if not isinstance(url, str):
            raise DatabaseError("Supabase Storage returned an invalid download URL.")
        media.append(
            {
                "uuid": row.get("uuid"),
                "file_type": row.get("file_type"),
                "caption": row.get("caption"),
                "url": url,
                "expires_in": 300,
            }
        )
    return success({"rows": media}, OperationCode.PUBLIC_DATA_READY)
