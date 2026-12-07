from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

import sentinel_api.supabase_client as supabase_client


class FakeQuery:
    def select(self, columns):
        assert columns == "id"
        return self

    def limit(self, count):
        assert count == 1
        return self

    def execute(self):
        return SimpleNamespace(data=[{"id": 1}])


@pytest.fixture(autouse=True)
def clear_client_cache():
    supabase_client._client_for.cache_clear()
    yield
    supabase_client._client_for.cache_clear()


@pytest.mark.parametrize(
    ("url", "key", "missing"),
    [
        ("https://sentinel.supabase.co", None, "SUPABASE_SERVICE_ROLE_KEY"),
        (None, "sb_secret_test", "SUPABASE_URL"),
    ],
)
def test_missing_environment_variable_returns_plain_error(
    monkeypatch, url, key, missing
):
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    if url is None:
        monkeypatch.delenv("SUPABASE_URL", raising=False)
    else:
        monkeypatch.setenv("SUPABASE_URL", url)
    if key is None:
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    else:
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", key)

    with pytest.raises(ValueError, match=f"{missing} is required"):
        supabase_client.get_supabase()


@pytest.mark.parametrize(
    "key",
    [
        "sb_publishable_public",
        "not-a-server-key",
        "eyJhbGciOiJub25lIn0.eyJyb2xlIjoiYW5vbiJ9.signature",
    ],
)
def test_server_connection_refuses_non_service_role_key(monkeypatch, key):
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", key)

    with pytest.raises(ValueError, match="service-role key"):
        supabase_client.get_supabase()


def test_server_connection_refuses_disabling_server_key_requirement():
    with pytest.raises(ValueError, match="SUPABASE_SERVICE_ROLE_KEY is required"):
        supabase_client.get_supabase(require_server_key=False)


def test_server_connection_supports_deprecated_supabase_key_fallback(monkeypatch):
    calls = []

    def create_mock_client(url, key, *, options):
        calls.append((url, key, options))
        return SimpleNamespace(table=lambda _name: FakeQuery())

    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.supabase.co/")
    monkeypatch.setenv("SUPABASE_KEY", "sb_secret_legacy")
    monkeypatch.setattr(supabase_client, "create_client", create_mock_client)

    supabase_client.get_supabase()

    assert calls[0][0:2] == ("https://sentinel.supabase.co", "sb_secret_legacy")


def test_server_connection_uses_cached_client_with_mock_database(monkeypatch):
    query = FakeQuery()
    clients = []
    calls = []

    def create_mock_client(url, key, *, options):
        calls.append((url, key, options))
        client = SimpleNamespace(table=lambda _name: query)
        clients.append(client)
        return client

    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.supabase.co/")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
    monkeypatch.setattr(supabase_client, "create_client", create_mock_client)

    first = supabase_client.get_supabase()
    second = supabase_client.get_supabase(require_server_key=True)
    result = first.table("privacy_notice").select("id").limit(1).execute()

    assert first is second is clients[0]
    assert result.data == [{"id": 1}]
    assert len(calls) == 1
    assert calls[0][0:2] == ("https://sentinel.supabase.co", "sb_secret_test")

    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_another")
    third = supabase_client.get_supabase()

    assert third is not first
    assert len(calls) == 2


def test_transport_retries_a_dropped_read_once():
    calls = []

    class DroppedFirstRead:
        def handle_request(self, request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ConnectError("connection dropped", request=request)
            return httpx.Response(200, content=b"ok", request=request)

        def close(self):
            pass

    transport = supabase_client._GatedRetryTransport()
    transport._transport.close()
    transport._transport = DroppedFirstRead()

    response = transport.handle_request(httpx.Request("GET", "https://example.test"))

    assert response.read() == b"ok"
    assert len(calls) == 2
    transport.close()


def test_transport_never_retries_a_dropped_write():
    calls = []

    class DroppedWrite:
        def handle_request(self, request):
            calls.append(request)
            raise httpx.ConnectError("connection dropped", request=request)

        def close(self):
            pass

    transport = supabase_client._GatedRetryTransport()
    transport._transport.close()
    transport._transport = DroppedWrite()

    with pytest.raises(httpx.ConnectError):
        transport.handle_request(
            httpx.Request("POST", "https://example.test", content=b"write")
        )

    assert len(calls) == 1
    transport.close()


def test_get_supabase_accepts_injectable_transport_without_caching(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"id": 1}], request=request)

    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")

    first = supabase_client.get_supabase(transport=httpx.MockTransport(handler))
    second = supabase_client.get_supabase(transport=httpx.MockTransport(handler))
    result = first.table("privacy_notice").select("id").limit(1).execute()

    assert first is not second
    assert result.data == [{"id": 1}]
    assert len(seen) == 1
    assert seen[0].headers["authorization"] == "Bearer sb_secret_test"


@pytest.mark.parametrize("timeout", [0.0, -1.0, 8.5, 10.0])
def test_get_supabase_rejects_out_of_bounds_timeout(monkeypatch, timeout):
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")

    with pytest.raises(ValueError, match="timeout"):
        supabase_client.get_supabase(timeout=timeout)


def test_transport_does_not_retry_when_total_deadline_is_exhausted():
    calls = []
    now = [100.0]

    class SlowFailingRead:
        def handle_request(self, request):
            calls.append(request)
            now[0] += 3.5  # exceeds the 3.0s total deadline on first attempt
            raise httpx.ReadTimeout("timed out", request=request)

        def close(self):
            pass

    transport = supabase_client._GatedRetryTransport(
        SlowFailingRead(),
        timeout=3.0,
        clock=lambda: now[0],
    )

    with pytest.raises(httpx.ReadTimeout):
        transport.handle_request(httpx.Request("GET", "https://example.test"))

    assert len(calls) == 1
    transport.close()


def test_transport_clamps_retry_timeout_to_remaining_deadline():
    seen_timeouts = []
    now = [100.0]

    class SlowFirstThenSuccess:
        def handle_request(self, request):
            seen_timeouts.append(request.extensions.get("timeout"))
            if len(seen_timeouts) == 1:
                now[0] += 1.25
                raise httpx.ConnectError("dropped", request=request)
            return httpx.Response(200, content=b"ok", request=request)

        def close(self):
            pass

    transport = supabase_client._GatedRetryTransport(
        SlowFirstThenSuccess(),
        timeout=3.0,
        clock=lambda: now[0],
    )

    response = transport.handle_request(httpx.Request("GET", "https://example.test"))

    assert response.read() == b"ok"
    assert len(seen_timeouts) == 2
    assert seen_timeouts[0]["read"] == pytest.approx(3.0)
    assert seen_timeouts[1]["read"] == pytest.approx(1.75)
    transport.close()
