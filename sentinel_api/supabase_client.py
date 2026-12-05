from __future__ import annotations

import base64
import json
import os
import threading
from functools import lru_cache
from typing import Any

import httpx
from dotenv import load_dotenv
from supabase import Client, create_client
from supabase.lib.client_options import SyncClientOptions

load_dotenv()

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


def _is_server_key(key: str) -> bool:
    if key.startswith("sb_publishable_"):
        return False
    if key.startswith("sb_secret_"):
        return True

    parts = key.split(".")
    if len(parts) != 3:
        return False
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims: Any = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, json.JSONDecodeError):
        return False
    return isinstance(claims, dict) and claims.get("role") == "service_role"


@lru_cache(maxsize=None)
def _client_for(url: str, key: str) -> Client:
    http_client = httpx.Client(
        timeout=1.25,
        http1=True,
        http2=False,
        transport=_GatedRetryTransport(),
    )
    return create_client(
        url,
        key,
        options=SyncClientOptions(httpx_client=http_client),
    )


def get_supabase(require_server_key: bool = False) -> Client:
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_KEY", "").strip()
    if not url or not key:
        missing = [
            name
            for name, value in (("SUPABASE_URL", url), ("SUPABASE_KEY", key))
            if not value
        ]
        variables = " and ".join(missing)
        verb = "is" if len(missing) == 1 else "are"
        raise ValueError(f"{variables} {verb} required")
    if require_server_key and not _is_server_key(key):
        raise ValueError("SUPABASE_KEY must be a Supabase service-role key")
    return _client_for(url.rstrip("/"), key)
