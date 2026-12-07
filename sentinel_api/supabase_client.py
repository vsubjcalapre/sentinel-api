from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from functools import lru_cache

import httpx
from supabase import Client, create_client
from supabase.lib.client_options import SyncClientOptions

from sentinel_api.config import Settings

DEFAULT_DB_TIMEOUT_SECONDS = 3.0
MAX_TIMEOUT_SECONDS = 8.0

_REQUEST_GATE = threading.BoundedSemaphore(6)


def validate_timeout(timeout: float, *, max_seconds: float = MAX_TIMEOUT_SECONDS) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
        or timeout > max_seconds
    ):
        raise ValueError(f"timeout must be between 0 and {max_seconds} seconds")
    return float(timeout)


class ResponseTooLargeError(httpx.TransportError):
    """Raised when an upstream response exceeds the configured byte limit."""


class _GatedRetryTransport(httpx.BaseTransport):
    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        *,
        max_response_bytes: int | None = None,
        timeout: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport or httpx.HTTPTransport()
        self._max_response_bytes = max_response_bytes
        self._timeout = validate_timeout(timeout) if timeout is not None else None
        self._clock = clock

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with _REQUEST_GATE:
            deadline = (
                self._clock() + self._timeout if self._timeout is not None else None
            )
            is_read = request.method.upper() in {"GET", "HEAD"}
            attempts = 2 if is_read else 1
            for attempt in range(attempts):
                if deadline is not None:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise httpx.ReadTimeout(
                            "request deadline exceeded", request=request
                        )
                    request.extensions["timeout"] = httpx.Timeout(remaining).as_dict()
                try:
                    response = self._transport.handle_request(request)
                    try:
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in response.iter_bytes():
                            total += len(chunk)
                            if (
                                self._max_response_bytes is not None
                                and total > self._max_response_bytes
                            ):
                                raise ResponseTooLargeError(
                                    "response exceeded maximum allowed size"
                                )
                            chunks.append(chunk)
                        content = b"".join(chunks)
                    finally:
                        response.close()
                    headers = httpx.Headers(response.headers)
                    for header in (
                        "content-encoding",
                        "content-length",
                        "transfer-encoding",
                    ):
                        headers.pop(header, None)
                    return httpx.Response(
                        status_code=response.status_code,
                        headers=headers,
                        content=content,
                        extensions=response.extensions,
                        request=request,
                    )
                except ResponseTooLargeError:
                    raise
                except httpx.TransportError:
                    if attempt + 1 == attempts:
                        raise
                    if deadline is not None and (deadline - self._clock()) <= 0:
                        raise
        raise RuntimeError("unreachable transport retry state")

    def close(self) -> None:
        self._transport.close()


def build_gated_http_client(
    *,
    timeout: float = DEFAULT_DB_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
    max_response_bytes: int | None = None,
) -> httpx.Client:
    validated_timeout = validate_timeout(timeout)
    return httpx.Client(
        timeout=validated_timeout,
        http1=True,
        http2=False,
        transport=_GatedRetryTransport(
            transport,
            max_response_bytes=max_response_bytes,
            timeout=validated_timeout,
        ),
    )


def _create_supabase_client(
    url: str,
    key: str,
    *,
    timeout: float = DEFAULT_DB_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> Client:
    http_client = build_gated_http_client(timeout=timeout, transport=transport)
    return create_client(
        url,
        key,
        options=SyncClientOptions(httpx_client=http_client),
    )


@lru_cache(maxsize=None)
def _client_for(url: str, key: str) -> Client:
    return _create_supabase_client(url, key, timeout=DEFAULT_DB_TIMEOUT_SECONDS)


def get_supabase(
    require_server_key: bool = True,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_DB_TIMEOUT_SECONDS,
) -> Client:
    if not require_server_key:
        raise ValueError(
            "SUPABASE_SERVICE_ROLE_KEY is required for server-side database access"
        )
    validated_timeout = validate_timeout(timeout)
    supabase_config = (settings or Settings.from_environment()).require_supabase()
    if transport is None and validated_timeout == DEFAULT_DB_TIMEOUT_SECONDS:
        return _client_for(supabase_config.url, supabase_config.service_role_key)
    return _create_supabase_client(
        supabase_config.url,
        supabase_config.service_role_key,
        timeout=validated_timeout,
        transport=transport,
    )
