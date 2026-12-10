from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import httpx

from sentinel_api.config import Settings
from sentinel_api.supabase_client import (
    ResponseTooLargeError,
    build_gated_http_client,
    validate_timeout,
)

DEFAULT_STORAGE_TIMEOUT_SECONDS = 5.0
MAX_OBJECT_BYTES = 10_485_760  # 10 MB (v1.0.0.sql observation_media.file_size cap)
DEFAULT_SIGNED_READ_TTL_SECONDS = 300
MAX_SIGNED_READ_TTL_SECONDS = 900
MAX_DELETE_BATCH_SIZE = 100
MAX_SIGN_BATCH_SIZE = 100

_LOGGER = logging.getLogger(__name__)
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]+\Z")


class StorageError(Exception):
    """Raised when the Supabase Storage API cannot complete a request."""


class StorageObjectNotFoundError(StorageError):
    """Raised when a requested Storage object does not exist."""


class StorageObjectTooLargeError(StorageError):
    """Raised when a downloaded Storage object exceeds ``MAX_OBJECT_BYTES``."""


def validate_storage_path(path: str) -> str:
    if not isinstance(path, str) or not path:
        raise ValueError("invalid storage path")
    if path.startswith("/") or path.endswith("/") or "\\" in path:
        raise ValueError("invalid storage path")
    segments = path.split("/")
    for segment in segments:
        if not segment or segment in {".", ".."} or _PATH_SEGMENT.fullmatch(segment) is None:
            raise ValueError("invalid storage path")
    return path


@dataclass(frozen=True)
class SignedUploadUrl:
    signed_url: str
    token: str | None
    path: str


@dataclass(frozen=True)
class StorageObject:
    content: bytes
    content_type: str | None


class SupabaseStorage:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_STORAGE_TIMEOUT_SECONDS,
    ) -> None:
        self._timeout = validate_timeout(timeout)
        resolved_settings = settings or Settings.from_environment()
        supabase_config = resolved_settings.require_supabase()
        storage_config = resolved_settings.require_storage()

        self._base_url = supabase_config.url.rstrip("/")
        self._service_role_key = supabase_config.service_role_key
        self._bucket = storage_config.bucket
        self._client = build_gated_http_client(
            timeout=self._timeout,
            transport=transport,
            max_response_bytes=MAX_OBJECT_BYTES,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SupabaseStorage:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def create_signed_upload_url(self, path: str) -> SignedUploadUrl:
        clean_path = validate_storage_path(path)
        response = self._request(
            "POST",
            f"/storage/v1/object/upload/sign/{self._bucket}/{clean_path}",
            json={},
        )
        self._raise_for_status(response, allow_not_found=False)
        payload = self._parse_json_object(response)
        raw_url = payload.get("url")
        if not isinstance(raw_url, str) or not raw_url:
            raise StorageError("Supabase Storage returned an invalid response")
        raw_token = payload.get("token")
        token = raw_token if isinstance(raw_token, str) and raw_token else None
        return SignedUploadUrl(
            signed_url=self._normalize_signed_url(raw_url),
            token=token,
            path=clean_path,
        )

    def download_object(self, path: str) -> StorageObject:
        clean_path = validate_storage_path(path)
        response = self._request(
            "GET",
            f"/storage/v1/object/{self._bucket}/{clean_path}",
        )
        self._raise_for_status(response, allow_not_found=True)
        content = response.content
        if len(content) > MAX_OBJECT_BYTES:
            raise StorageObjectTooLargeError("Storage object exceeds maximum allowed size")
        return StorageObject(
            content=content,
            content_type=response.headers.get("content-type"),
        )

    def overwrite_object(
        self,
        path: str,
        content: bytes,
        *,
        content_type: str,
    ) -> None:
        clean_path = validate_storage_path(path)
        if not isinstance(content, (bytes, bytearray)):
            raise ValueError("content must be bytes")
        if len(content) == 0:
            raise ValueError("content must not be empty")
        if len(content) > MAX_OBJECT_BYTES:
            raise ValueError(f"content size must not exceed {MAX_OBJECT_BYTES} bytes")
        if not isinstance(content_type, str) or not content_type.strip():
            raise ValueError("content_type must be a non-empty MIME type")

        response = self._request(
            "PUT",
            f"/storage/v1/object/{self._bucket}/{clean_path}",
            content=bytes(content),
            extra_headers={
                "Content-Type": content_type.strip(),
                "x-upsert": "true",
            },
        )
        self._raise_for_status(response, allow_not_found=False)

    def delete_objects(self, paths: Sequence[str]) -> list[str]:
        if len(paths) > MAX_DELETE_BATCH_SIZE:
            raise ValueError(
                f"delete batch size must not exceed {MAX_DELETE_BATCH_SIZE}"
            )
        if not paths:
            return []

        clean_paths = [validate_storage_path(path) for path in paths]
        response = self._request(
            "DELETE",
            f"/storage/v1/object/{self._bucket}",
            json={"prefixes": clean_paths},
        )
        self._raise_for_status(response, allow_not_found=False)

        payload = self._parse_json(response)
        if not isinstance(payload, list):
            raise StorageError("Supabase Storage returned an invalid response")

        deleted: list[str] = []
        for item in payload:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise StorageError("Supabase Storage returned an invalid response")
            deleted.append(item["name"])
        return deleted

    def create_signed_read_url(
        self,
        path: str,
        *,
        exif_stripped_at: datetime | str | None,
        expires_in: int = DEFAULT_SIGNED_READ_TTL_SECONDS,
    ) -> str:
        clean_path = validate_storage_path(path)
        self._validate_exif_stripped_at(exif_stripped_at)
        self._validate_expires_in(expires_in)

        response = self._request(
            "POST",
            f"/storage/v1/object/sign/{self._bucket}/{clean_path}",
            json={"expiresIn": expires_in},
        )
        self._raise_for_status(response, allow_not_found=True)
        payload = self._parse_json_object(response)
        raw_url = payload.get("signedURL") or payload.get("signedUrl")
        if not isinstance(raw_url, str) or not raw_url:
            raise StorageError("Supabase Storage returned an invalid response")
        return self._normalize_signed_url(raw_url)

    def create_signed_read_urls(
        self,
        items: Sequence[tuple[str, datetime | str | None]],
        *,
        expires_in: int = DEFAULT_SIGNED_READ_TTL_SECONDS,
    ) -> dict[str, str]:
        self._validate_expires_in(expires_in)
        if not items:
            return {}

        unique_paths: list[str] = []
        seen_paths: set[str] = set()
        for path, exif_stripped_at in items:
            clean_path = validate_storage_path(path)
            self._validate_exif_stripped_at(exif_stripped_at)
            if clean_path not in seen_paths:
                seen_paths.add(clean_path)
                unique_paths.append(clean_path)

        if len(unique_paths) > MAX_SIGN_BATCH_SIZE:
            raise ValueError(
                f"sign batch size must not exceed {MAX_SIGN_BATCH_SIZE}"
            )

        response = self._request(
            "POST",
            f"/storage/v1/object/sign/{self._bucket}",
            json={"expiresIn": expires_in, "paths": unique_paths},
        )
        self._raise_for_status(response, allow_not_found=False)

        payload = self._parse_json(response)
        if not isinstance(payload, list):
            raise StorageError("Supabase Storage returned an invalid response")

        signed_urls: dict[str, str] = {}
        for entry in payload:
            if not isinstance(entry, dict):
                raise StorageError("Supabase Storage returned an invalid response")
            entry_path = entry.get("path")
            if not isinstance(entry_path, str) or not entry_path:
                raise StorageError("Supabase Storage returned an invalid response")
            raw_url = entry.get("signedURL") or entry.get("signedUrl")
            if entry.get("error") or not isinstance(raw_url, str) or not raw_url:
                _LOGGER.warning("Skipping media item that failed batch read URL signing")
                continue
            signed_urls[entry_path] = self._normalize_signed_url(raw_url)
        return signed_urls

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        json: object | None = None,
        content: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._service_role_key}",
            "apikey": self._service_role_key,
        }
        if extra_headers:
            headers.update(extra_headers)
        try:
            return self._client.request(
                method,
                f"{self._base_url}{endpoint}",
                headers=headers,
                json=json,
                content=content,
            )
        except ResponseTooLargeError as error:
            raise StorageObjectTooLargeError(
                "Storage object exceeds maximum allowed size"
            ) from error
        except Exception as error:
            raise StorageError("Supabase Storage request failed") from error

    def _normalize_signed_url(self, raw_url: str) -> str:
        if raw_url.startswith(("http://", "https://")):
            return raw_url
        if raw_url.startswith("/storage/v1/"):
            return f"{self._base_url}{raw_url}"
        if raw_url.startswith("/"):
            return f"{self._base_url}/storage/v1{raw_url}"
        return f"{self._base_url}/storage/v1/{raw_url}"

    @classmethod
    def _is_not_found_response(cls, response: httpx.Response) -> bool:
        if response.status_code == 404:
            return True
        if response.status_code != 400:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        if not isinstance(payload, dict):
            return False
        return (
            str(payload.get("statusCode", "")) == "404"
            or payload.get("error") == "not_found"
            or payload.get("code") == "NoSuchKey"
        )

    @classmethod
    def _raise_for_status(cls, response: httpx.Response, *, allow_not_found: bool) -> None:
        if allow_not_found and cls._is_not_found_response(response):
            raise StorageObjectNotFoundError("Storage object was not found")
        if not 200 <= response.status_code < 300:
            raise StorageError("Supabase Storage request failed")

    @staticmethod
    def _parse_json(response: httpx.Response) -> object:
        try:
            return response.json()
        except ValueError as error:
            raise StorageError("Supabase Storage returned an invalid response") from error

    @classmethod
    def _parse_json_object(cls, response: httpx.Response) -> dict[str, object]:
        payload = cls._parse_json(response)
        if not isinstance(payload, dict):
            raise StorageError("Supabase Storage returned an invalid response")
        return payload

    @staticmethod
    def _validate_expires_in(expires_in: int) -> None:
        if (
            isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or not 1 <= expires_in <= MAX_SIGNED_READ_TTL_SECONDS
        ):
            raise ValueError(
                f"expires_in must be between 1 and {MAX_SIGNED_READ_TTL_SECONDS} seconds"
            )

    @staticmethod
    def _validate_exif_stripped_at(exif_stripped_at: datetime | str | None) -> None:
        if isinstance(exif_stripped_at, datetime):
            return
        if isinstance(exif_stripped_at, str) and exif_stripped_at.strip():
            return
        raise ValueError(
            "cannot issue signed read URL before exif_stripped_at is set"
        )
