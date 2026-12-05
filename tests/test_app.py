from __future__ import annotations

import logging

import pytest

from sentinel_api.auth import (
    SessionAuthenticationNotConfigured,
    authenticate_bearer_token,
)
from sentinel_api.config import Settings
from sentinel_api.operation_codes import OperationCode
import app as app_module
from app import create_app


class FakeHealthQuery:
    def select(self, columns):
        assert columns == "id"
        return self

    def limit(self, count):
        assert count == 1
        return self

    def execute(self):
        return None


class FakeSupabase:
    def table(self, name):
        assert name == "privacy_notice"
        return FakeHealthQuery()


@pytest.fixture(autouse=True)
def mock_supabase(monkeypatch):
    monkeypatch.setattr(app_module, "get_supabase", lambda **_kwargs: FakeSupabase())
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.delenv("CODE_NAME_WEB_PROXY_KEY", raising=False)
    monkeypatch.setenv("CODE_NAME_API_PROXY_KEY", "api-response-secret")


def make_app():
    return create_app(
        Settings(
            cors_allowed_origins=frozenset({"https://client.example"}),
        )
    )


def test_health_uses_standard_envelope():
    response = make_app().test_client().get("/api/health")

    assert response.status_code == 200
    assert response.headers["X-Code-Name-Api-Proxy-Key"] == "api-response-secret"
    assert response.get_json() == {
        "data": {"status": "ok"},
        "feedback": {
            "opCode": OperationCode.HEALTH_OK.value,
            "message": "Service is healthy.",
        },
    }


def test_health_returns_unavailable_when_supabase_query_fails(monkeypatch):
    def fail_query(**_kwargs):
        raise RuntimeError("private database detail")

    monkeypatch.setattr(app_module, "get_supabase", fail_query)
    response = make_app().test_client().get("/api/health")

    assert response.status_code == 503
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.DATABASE_UNAVAILABLE.value
    )
    assert "private database detail" not in response.get_data(as_text=True)


def test_web_proxy_guard_fails_closed_when_key_is_missing_in_vercel(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    response = make_app().test_client().get(
        "/api/health",
        headers={"Origin": "https://client.example"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.WEB_PROXY_FORBIDDEN.value
    )
    assert response.get_json()["feedback"]["message"] == (
        "This route is available only through the web application."
    )
    assert response.get_json()["feedback"]["opCode"] != OperationCode.AUTH_REQUIRED.value
    assert response.headers["X-Code-Name-Api-Proxy-Key"] == "api-response-secret"


def test_web_proxy_guard_rejects_wrong_key(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("CODE_NAME_WEB_PROXY_KEY", "expected-web-key")
    response = make_app().test_client().get(
        "/api/health",
        headers={"X-Code-Name-Web-Proxy-Key": "wrong-web-key"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.WEB_PROXY_FORBIDDEN.value
    )


def test_web_proxy_guard_accepts_matching_key(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("CODE_NAME_WEB_PROXY_KEY", "expected-web-key")
    response = make_app().test_client().get(
        "/api/health",
        headers={"X-Code-Name-Web-Proxy-Key": "expected-web-key"},
    )

    assert response.status_code == 200
    assert response.get_json()["feedback"]["opCode"] == OperationCode.HEALTH_OK.value


def test_allowlisted_origin_receives_cors_headers():
    response = make_app().test_client().get(
        "/api/health",
        headers={"Origin": "https://client.example"},
    )

    assert response.headers["Access-Control-Allow-Origin"] == "https://client.example"
    assert "Origin" in response.headers["Vary"]


def test_cors_preflight_rejects_unlisted_origins():
    response = make_app().test_client().options(
        "/api/health",
        headers={"Origin": "https://unlisted.example"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.CORS_ORIGIN_DENIED.value
    )
    assert "Access-Control-Allow-Origin" not in response.headers


def test_cors_preflight_allows_only_registered_route_methods():
    response = make_app().test_client().options(
        "/api/health",
        headers={"Origin": "https://client.example"},
    )

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Methods"] == "GET, OPTIONS"


def test_not_found_response_uses_envelope():
    response = make_app().test_client().get("/not-a-route")

    assert response.status_code == 404
    assert response.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value


def test_unexpected_error_is_logged_but_not_exposed(caplog):
    app = make_app()

    @app.get("/test/error")
    def raise_error():
        raise RuntimeError("private exception detail")

    with caplog.at_level(logging.ERROR):
        response = app.test_client().get("/test/error")

    assert response.status_code == 500
    assert "private exception detail" not in response.get_data(as_text=True)
    assert "private exception detail" in caplog.text


def test_bearer_session_stub_fails_closed_until_configured():
    try:
        authenticate_bearer_token("Bearer opaque-token")
    except SessionAuthenticationNotConfigured:
        pass
    else:
        raise AssertionError("an unconfigured session verifier must fail closed")
