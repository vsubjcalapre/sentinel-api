from __future__ import annotations

import threading
from functools import lru_cache

import httpx
from supabase import Client, create_client
from supabase.lib.client_options import SyncClientOptions

from sentinel_api.config import Settings

_REQUEST_GATE = threading.BoundedSemaphore(6)


class _GatedRetryTransport(httpx.BaseTransport):
    def __init__(self) -> None:
        self._transport = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with _REQUEST_GATE:
            is_read = request.method.upper() in {"GET", "HEAD"}
            attempts = 2 if is_read else 1
            for attempt in range(attempts):
                try:
                    response = self._transport.handle_request(request)
                    content = b"".join(response.iter_bytes())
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
                except httpx.TransportError:
                    if attempt + 1 == attempts:
                        raise
        raise RuntimeError("unreachable transport retry state")

    def close(self) -> None:
        self._transport.close()


@lru_cache(maxsize=None)
def _client_for(url: str, key: str) -> Client:
    http_client = httpx.Client(
        timeout=3.0,
        http1=True,
        http2=False,
        transport=_GatedRetryTransport(),
    )
    return create_client(
        url,
        key,
        options=SyncClientOptions(httpx_client=http_client),
    )


def get_supabase(
    require_server_key: bool = True,
    *,
    settings: Settings | None = None,
) -> Client:
    if not require_server_key:
        raise ValueError(
            "SUPABASE_SERVICE_ROLE_KEY is required for server-side database access"
        )
    supabase_config = (settings or Settings.from_environment()).require_supabase()
    return _client_for(supabase_config.url, supabase_config.service_role_key)
