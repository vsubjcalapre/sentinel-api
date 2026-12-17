from __future__ import annotations

import logging
import re

import pytest

from app import create_app
from sentinel_api.auth import (
    SessionAuthenticationNotConfigured,
    authenticate_bearer_token,
)
from sentinel_api.config import Settings
from sentinel_api.database import OwnershipConflictError
from sentinel_api.errors import (
    ClaimRequiredError,
    ObservationAlreadyClaimedError,
    ReasonRequiredError,
    SelfClaimNotAllowedError,
    TaxonRequiredError,
)
from sentinel_api.operation_codes import OperationCode
from sentinel_api.storage import StorageError


def make_app():
    return create_app(
        Settings(
            cors_allowed_origins=frozenset({"https://client.example"}),
        )
    )


def test_health_works_without_external_credentials():
    settings = Settings.from_environment({})
    app = create_app(settings)
    client = app.test_client()

    for path in ("/v1/health", "/api/health"):
        response = client.get(path)

        assert app.config["SETTINGS"] is settings
        assert response.status_code == 200
        assert response.get_json() == {
            "data": {"status": "ok"},
            "feedback": {
                "opCode": OperationCode.HEALTH_OK.value,
                "message": "Service is healthy.",
            },
        }


def test_allowlisted_origin_receives_cors_headers():
    client = make_app().test_client()
    for path in ("/v1/health", "/v1/openapi.json", "/api/health"):
        response = client.get(
            path,
            headers={"Origin": "https://client.example"},
        )

        assert response.headers["Access-Control-Allow-Origin"] == "https://client.example"
        assert "Origin" in response.headers["Vary"]


def test_cors_preflight_rejects_unlisted_origins():
    client = make_app().test_client()
    for path in ("/v1/health", "/v1/openapi.json", "/api/health"):
        response = client.options(
            path,
            headers={"Origin": "https://unlisted.example"},
        )

        assert response.status_code == 403
        assert response.get_json()["feedback"]["opCode"] == (
            OperationCode.CORS_ORIGIN_DENIED.value
        )
        assert "Access-Control-Allow-Origin" not in response.headers


def test_cors_preflight_allows_only_registered_route_methods():
    client = make_app().test_client()
    for path in ("/v1/health", "/v1/openapi.json", "/api/health"):
        response = client.options(
            path,
            headers={"Origin": "https://client.example"},
        )

        assert response.status_code == 200
        assert response.headers["Access-Control-Allow-Methods"] == "GET, OPTIONS"


def test_cors_preflight_on_unknown_route_returns_not_found():
    response = make_app().test_client().options(
        "/v1/does-not-exist",
        headers={"Origin": "https://client.example"},
    )

    assert response.status_code == 404
    assert response.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value


def test_not_found_response_uses_envelope():
    response = make_app().test_client().get("/not-a-route")

    assert response.status_code == 404
    assert response.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value


def test_every_registered_v1_operation_returns_json_envelope_or_raw_openapi():
    app = create_app(Settings.from_environment({}))
    client = app.test_client()
    uuid = "11111111-1111-4111-8111-111111111111"
    path_parameter = re.compile(r"<(?:[^:>]+:)?([^>]+)>")

    operations = {
        (rule.rule, method)
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith("/v1/")
        for method in (rule.methods or set()) - {"HEAD", "OPTIONS"}
    }
    assert operations

    for rule, method in sorted(operations):
        path = path_parameter.sub(uuid, rule)
        response = client.open(path, method=method)
        if path == "/v1/openapi.json":
            assert response.status_code == 200
            assert response.mimetype == "application/json"
            assert response.get_json()["openapi"] == "3.1.0"
            continue

        assert response.mimetype == "application/json", f"{method} {path}"
        body = response.get_json()
        assert isinstance(body, dict), f"{method} {path}"
        assert set(body) == {"data", "feedback"}, f"{method} {path}: {body}"
        assert set(body["feedback"]) == {"opCode", "message"}, f"{method} {path}"


def test_contributor_observation_routes_require_authentication():
    client = make_app().test_client()
    requests = (
        ("get", "/v1/me/observations"),
        ("get", "/v1/me/observations/11111111-1111-4111-8111-111111111111"),
        ("post", "/v1/uploads"),
        ("post", "/v1/observations"),
        ("patch", "/v1/me/observations/11111111-1111-4111-8111-111111111111"),
        ("post", "/v1/observations/11111111-1111-4111-8111-111111111111/withdraw"),
    )

    for method, path in requests:
        response = getattr(client, method)(path)

        assert response.status_code == 401
        assert response.get_json()["feedback"]["opCode"] == (
            OperationCode.AUTH_REQUIRED.value
        )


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


def test_storage_error_returns_503_service_unavailable_without_detail(caplog):
    app = make_app()

    @app.get("/test/storage-error")
    def raise_storage_error():
        raise StorageError("private storage detail")

    with caplog.at_level(logging.ERROR):
        response = app.test_client().get("/test/storage-error")

    assert response.status_code == 503
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.SERVICE_UNAVAILABLE.value
    )
    assert "private storage detail" not in response.get_data(as_text=True)
    assert "private storage detail" in caplog.text


def test_ownership_conflict_error_returns_403_forbidden():
    app = make_app()

    @app.get("/test/ownership-conflict")
    def raise_ownership_conflict():
        raise OwnershipConflictError("row owned by another account")

    response = app.test_client().get("/test/ownership-conflict")

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == OperationCode.FORBIDDEN.value
    assert "row owned by another account" not in response.get_data(as_text=True)


def test_bearer_session_stub_fails_closed_until_configured():
    try:
        authenticate_bearer_token("Bearer opaque-token")
    except SessionAuthenticationNotConfigured:
        pass
    else:
        raise AssertionError("an unconfigured session verifier must fail closed")


# ---- Reviewer error handlers --------------------------------------------------


@pytest.mark.parametrize(
    ("error", "status", "op_code"),
    [
        (ObservationAlreadyClaimedError, 409, OperationCode.ALREADY_CLAIMED),
        (SelfClaimNotAllowedError, 403, OperationCode.SELF_CLAIM_NOT_ALLOWED),
        (ClaimRequiredError, 409, OperationCode.CLAIM_REQUIRED),
        (ReasonRequiredError, 400, OperationCode.REASON_REQUIRED),
        (TaxonRequiredError, 400, OperationCode.TAXON_REQUIRED),
    ],
)
def test_reviewer_errors_map_to_their_status_and_operation_code(error, status, op_code):
    app = make_app()

    @app.get("/test/reviewer-error")
    def raise_reviewer_error():
        raise error("private reviewer detail")

    response = app.test_client().get("/test/reviewer-error")

    assert response.status_code == status
    body = response.get_json()
    assert body["data"] is None
    assert body["feedback"]["opCode"] == op_code.value
    assert "private reviewer detail" not in response.get_data(as_text=True)
