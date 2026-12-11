from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

import httpx
import pytest

from app import create_app
from sentinel_api.config import Settings
from sentinel_api.database import (
    ConsentRejectedByDatabaseError,
    DatabaseError,
    QueryFilter,
    SupabaseDatabase,
)
from sentinel_api.jwt_verifier import Session
from sentinel_api.operation_codes import OperationCode
from sentinel_api.profile import parse_display_name, resolve_notice_url

NOTICE_V1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
NOTICE_V2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CONTRIBUTOR = "11111111-1111-4111-8111-111111111111"
NEWCOMER = "22222222-2222-4222-8222-222222222222"
ADMINISTRATOR = "33333333-3333-4333-8333-333333333333"
ARCHIVED = "44444444-4444-4444-8444-444444444444"
MISSING_OBSERVATION = "99999999-9999-4999-8999-999999999999"
CONSENT_FIELDS = ("consentNoticeUuid", "consentGivenAt", "licenseAcceptedAt")


class FakeDatabase:
    """In-memory stand-in for SupabaseDatabase covering the profile routes."""

    def __init__(self) -> None:
        self.notices: dict[str, dict[str, Any]] = {
            NOTICE_V1: {
                "uuid": NOTICE_V1,
                "version": "1.0",
                "url": "/privacy",
                "effectiveAt": "2026-11-01T00:00:00+08:00",
            },
            NOTICE_V2: {
                "uuid": NOTICE_V2,
                "version": "2.0",
                "url": "/privacy",
                "effectiveAt": "2026-12-01T00:00:00+08:00",
            },
        }
        self.current_notice_uuid: str | None = NOTICE_V1
        self.profiles: dict[str, dict[str, Any]] = {
            CONTRIBUTOR: _profile(CONTRIBUTOR, "Ana", consent_notice_uuid=NOTICE_V1),
            NEWCOMER: _profile(NEWCOMER, "Ben"),
            ADMINISTRATOR: _profile(
                ADMINISTRATOR,
                "Cora",
                role="administrator",
                public_attribution_enabled=False,
                consent_notice_uuid=NOTICE_V1,
            ),
        }
        self.update_calls: list[dict[str, object]] = []
        self.audit_rows: list[dict[str, object]] = []
        self.fail_profile_update = False

    def current_privacy_notice_uuid(self) -> str | None:
        return self.current_notice_uuid

    def get_by_uuid(self, table: str, row_uuid: str, *, columns=None):
        source = {"profile": self.profiles, "privacy_notice": self.notices}[table]
        row = source.get(row_uuid)
        if row is None:
            return None
        if columns is None:
            return copy.deepcopy(row)
        return {column: row.get(column) for column in columns}

    def get_one(self, table: str, *, filters, columns=None):
        assert table == "observation"
        return None

    def update(self, table: str, values, *, filters):
        assert table == "profile"
        self.update_calls.append(dict(values))
        if self.fail_profile_update:
            raise DatabaseError("Supabase request failed")
        assert QueryFilter(column="archivedAt", operator="is", value=None) in filters
        uuid_filter = next(f for f in filters if f.column == "uuid")
        row = self.profiles.get(uuid_filter.value)
        if row is None or row.get("archivedAt") is not None:
            return []
        updated = {**row, **values}
        # profile_consent_complete_chk: all three consent columns or none.
        consent_set = [updated.get(column) is not None for column in CONSENT_FIELDS]
        if any(consent_set) and not all(consent_set):
            raise DatabaseError("profile_consent_complete_chk")
        self.profiles[uuid_filter.value] = updated
        return [copy.deepcopy(updated)]

    def insert(self, table: str, row):
        assert table == "audit_log"
        self.audit_rows.append(dict(row))
        return dict(row)


def _profile(
    account_uuid: str,
    display_name: str,
    *,
    role: str = "contributor",
    public_attribution_enabled: bool = True,
    consent_notice_uuid: str | None = None,
) -> dict[str, Any]:
    consent_time = "2026-11-02T08:00:00+00:00" if consent_notice_uuid else None
    return {
        "uuid": account_uuid,
        "displayName": display_name,
        "role": role,
        "publicAttributionEnabled": public_attribution_enabled,
        "consentNoticeUuid": consent_notice_uuid,
        "consentGivenAt": consent_time,
        "licenseAcceptedAt": consent_time,
        "archivedAt": None,
    }


def _verifier(token: str) -> Session | None:
    accounts = {
        "contributor-token": CONTRIBUTOR,
        "newcomer-token": NEWCOMER,
        "administrator-token": ADMINISTRATOR,
        "archived-token": ARCHIVED,
    }
    account_uuid = accounts.get(token)
    if account_uuid is None:
        return None
    return Session(access_token=token, account_uuid=account_uuid)


def _make_app(db: object | None = None, *, settings: Settings | None = None):
    fake_db = db if db is not None else FakeDatabase()
    app = create_app(settings or Settings(), verifier=_verifier, db=fake_db)
    return app.test_client(), fake_db


def _auth(token: str = "contributor-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _consent_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "privacyNoticeUuid": NOTICE_V1,
        "acceptPrivacyNotice": True,
        "acceptLicense": True,
        "displayName": "Ben",
        "attributionPreference": "display_name",
    }
    body.update(overrides)
    return body


def _op_code(response) -> str:
    return response.get_json()["feedback"]["opCode"]


# ---- GET /v1/privacy-notice ------------------------------------------------


def test_privacy_notice_is_public_and_returns_the_notice_in_effect():
    client, _ = _make_app()

    response = client.get("/v1/privacy-notice")

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.PRIVACY_NOTICE_OK.value
    assert response.get_json()["data"] == {
        "uuid": NOTICE_V1,
        "version": "1.0",
        "url": "/privacy",
        "effectiveAt": "2026-11-01T00:00:00+08:00",
    }


def test_privacy_notice_current_alias_matches_the_canonical_route():
    client, _ = _make_app()

    canonical = client.get("/v1/privacy-notice")
    compatibility_alias = client.get("/v1/privacy-notice/current")

    assert compatibility_alias.status_code == canonical.status_code == 200
    assert compatibility_alias.get_json() == canonical.get_json()


def test_privacy_notice_url_is_absolute_when_public_web_base_url_is_set():
    settings = Settings.from_environment({"PUBLIC_WEB_BASE_URL": "https://biomap.example/"})
    client, _ = _make_app(settings=settings)

    response = client.get("/v1/privacy-notice")

    assert response.get_json()["data"]["url"] == "https://biomap.example/privacy"


@pytest.mark.parametrize(
    ("stored", "base", "expected"),
    [
        ("/privacy", None, "/privacy"),
        ("/privacy", "https://biomap.example", "https://biomap.example/privacy"),
        ("privacy", "https://biomap.example", "https://biomap.example/privacy"),
        ("https://other.example/privacy", "https://biomap.example", "https://other.example/privacy"),
        ("//other.example/privacy", "https://biomap.example", "//other.example/privacy"),
    ],
)
def test_resolve_notice_url_only_rewrites_relative_urls(stored, base, expected):
    assert resolve_notice_url(stored, base) == expected


def test_privacy_notice_returns_503_when_no_notice_is_in_effect():
    db = FakeDatabase()
    db.current_notice_uuid = None
    client, _ = _make_app(db)

    response = client.get("/v1/privacy-notice")

    assert response.status_code == 503
    assert _op_code(response) == OperationCode.SERVICE_UNAVAILABLE.value
    assert response.get_json()["data"] is None


# ---- Authentication ----------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/v1/me"), ("PATCH", "/v1/me"), ("POST", "/v1/me/consent")],
)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer unknown-token"}])
def test_profile_routes_require_a_session(method, path, headers):
    client, db = _make_app()

    response = client.open(path, method=method, headers=headers, json={})

    assert response.status_code == 401
    assert _op_code(response) == OperationCode.AUTH_REQUIRED.value
    assert db.update_calls == []
    assert db.audit_rows == []


# ---- GET /v1/me ----------------------------------------------------------------


def test_get_me_works_before_consent_is_given():
    client, _ = _make_app()

    response = client.get("/v1/me", headers=_auth("newcomer-token"))

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.PROFILE_OK.value
    assert response.get_json()["data"] == {
        "displayName": "Ben",
        "role": "contributor",
        "attributionPreference": "display_name",
        "consentPolicyVersion": None,
        "consentRecordedAt": None,
        "consentCurrent": False,
    }


def test_get_me_maps_role_and_anonymous_attribution():
    client, _ = _make_app()

    response = client.get("/v1/me", headers=_auth("administrator-token"))

    data = response.get_json()["data"]
    assert data["role"] == "administrator"
    assert data["attributionPreference"] == "anonymous"
    assert data["consentPolicyVersion"] == "1.0"
    assert data["consentRecordedAt"] == "2026-11-02T08:00:00+00:00"
    assert data["consentCurrent"] is True


# ---- Acceptance: a new Privacy Notice blocks writes until re-consent ---------


def test_new_notice_version_blocks_writes_until_reconsent_and_never_returns_503():
    client, db = _make_app()
    retry_path = f"/v1/me/observations/{MISSING_OBSERVATION}/ai/retry"

    # Consent to v1 is current: the write gate lets the request through.
    assert client.post(retry_path, headers=_auth()).status_code == 404

    db.current_notice_uuid = NOTICE_V2

    me = client.get("/v1/me", headers=_auth()).get_json()["data"]
    assert me["consentPolicyVersion"] == "1.0"
    assert me["consentCurrent"] is False

    blocked = client.post(retry_path, headers=_auth())
    assert blocked.status_code == 403
    assert blocked.status_code != 503
    assert _op_code(blocked) == OperationCode.CONSENT_REQUIRED.value
    assert "Retry-After" not in blocked.headers

    renewed = client.post(
        "/v1/me/consent",
        headers=_auth(),
        json=_consent_body(privacyNoticeUuid=NOTICE_V2, displayName="Ana"),
    )
    assert renewed.status_code == 200
    assert renewed.get_json()["data"]["consentPolicyVersion"] == "2.0"
    assert renewed.get_json()["data"]["consentCurrent"] is True

    me = client.get("/v1/me", headers=_auth()).get_json()["data"]
    assert me["consentPolicyVersion"] == "2.0"
    assert me["consentCurrent"] is True

    # The gate passes again; the missing Observation is now the only problem.
    after = client.post(retry_path, headers=_auth())
    assert after.status_code == 404
    assert _op_code(after) == OperationCode.NOT_FOUND.value


# ---- POST /v1/me/consent -------------------------------------------------------


def test_consent_is_saved_in_one_update_with_server_set_timestamps():
    client, db = _make_app()

    response = client.post(
        "/v1/me/consent",
        headers=_auth("newcomer-token"),
        json=_consent_body(displayName="  Ben Cruz  ", attributionPreference="anonymous"),
    )

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.CONSENT_RECORDED.value
    assert len(db.update_calls) == 1
    update = db.update_calls[0]
    assert set(update) == {
        "displayName",
        "publicAttributionEnabled",
        "consentNoticeUuid",
        "consentGivenAt",
        "licenseAcceptedAt",
    }
    assert update["displayName"] == "Ben Cruz"
    assert update["publicAttributionEnabled"] is False
    assert update["consentNoticeUuid"] == NOTICE_V1
    assert update["consentGivenAt"] == update["licenseAcceptedAt"]
    assert datetime.fromisoformat(str(update["consentGivenAt"])).tzinfo is not None

    assert response.get_json()["data"] == {
        "displayName": "Ben Cruz",
        "role": "contributor",
        "attributionPreference": "anonymous",
        "consentPolicyVersion": "1.0",
        "consentRecordedAt": update["consentGivenAt"],
        "consentCurrent": True,
    }
    assert db.audit_rows == [
        {
            "action": "consent.recorded",
            "entityType": "profile",
            "entityUuid": NEWCOMER,
            "createdBy": NEWCOMER,
        }
    ]


@pytest.mark.parametrize(
    "body",
    [
        _consent_body(acceptLicense=False),
        _consent_body(acceptPrivacyNotice=False),
        _consent_body(acceptLicense="true"),
        _consent_body(acceptPrivacyNotice=1),
        {k: v for k, v in _consent_body().items() if k != "acceptLicense"},
        {k: v for k, v in _consent_body().items() if k != "privacyNoticeUuid"},
        {k: v for k, v in _consent_body().items() if k != "displayName"},
        _consent_body(privacyNoticeUuid="not-a-uuid"),
        _consent_body(displayName=""),
        _consent_body(attributionPreference="public"),
        # Clients never send consent times; the server sets them.
        _consent_body(consentGivenAt="2020-01-01T00:00:00Z"),
        _consent_body(licenseAcceptedAt="2020-01-01T00:00:00Z"),
        _consent_body(role="administrator"),
        [],
        "consent",
    ],
)
def test_incomplete_or_invalid_consent_saves_nothing(body):
    client, db = _make_app()
    before = copy.deepcopy(db.profiles[NEWCOMER])

    response = client.post("/v1/me/consent", headers=_auth("newcomer-token"), json=body)

    assert response.status_code == 400
    assert _op_code(response) == OperationCode.VALIDATION_ERROR.value
    assert db.update_calls == []
    assert db.audit_rows == []
    assert db.profiles[NEWCOMER] == before


def test_consent_without_a_json_body_saves_nothing():
    client, db = _make_app()

    response = client.post(
        "/v1/me/consent",
        headers=_auth("newcomer-token"),
        data="acceptLicense=true",
        content_type="application/x-www-form-urlencoded",
    )

    assert response.status_code == 400
    assert db.update_calls == []


def test_consent_to_an_outdated_notice_returns_409_and_saves_nothing():
    client, db = _make_app()
    db.current_notice_uuid = NOTICE_V2

    response = client.post(
        "/v1/me/consent",
        headers=_auth("newcomer-token"),
        json=_consent_body(privacyNoticeUuid=NOTICE_V1),
    )

    assert response.status_code == 409
    assert _op_code(response) == OperationCode.CONFLICT.value
    assert db.update_calls == []
    assert db.audit_rows == []


def test_consent_returns_503_when_no_notice_is_in_effect():
    client, db = _make_app()
    db.current_notice_uuid = None

    response = client.post("/v1/me/consent", headers=_auth("newcomer-token"), json=_consent_body())

    assert response.status_code == 503
    assert _op_code(response) == OperationCode.SERVICE_UNAVAILABLE.value
    assert db.update_calls == []


def test_consent_database_failure_leaves_no_partial_consent_and_no_audit():
    client, db = _make_app()
    db.fail_profile_update = True

    response = client.post("/v1/me/consent", headers=_auth("newcomer-token"), json=_consent_body())

    assert response.status_code == 503
    assert _op_code(response) == OperationCode.DATABASE_UNAVAILABLE.value
    assert all(db.profiles[NEWCOMER][column] is None for column in CONSENT_FIELDS)
    assert db.audit_rows == []


def test_consent_accepts_an_uppercase_notice_uuid():
    client, db = _make_app()

    response = client.post(
        "/v1/me/consent",
        headers=_auth("newcomer-token"),
        json=_consent_body(privacyNoticeUuid=NOTICE_V1.upper()),
    )

    assert response.status_code == 200
    assert db.update_calls[0]["consentNoticeUuid"] == NOTICE_V1


# ---- PATCH /v1/me ------------------------------------------------------------


def test_patch_me_updates_profile_and_audits_identifiers_only():
    client, db = _make_app()

    response = client.patch(
        "/v1/me",
        headers=_auth(),
        json={"displayName": " Ana Reyes ", "attributionPreference": "anonymous"},
    )

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.PROFILE_UPDATED.value
    assert db.update_calls == [{"displayName": "Ana Reyes", "publicAttributionEnabled": False}]
    data = response.get_json()["data"]
    assert data["displayName"] == "Ana Reyes"
    assert data["attributionPreference"] == "anonymous"
    assert db.audit_rows == [
        {
            "action": "profile.updated",
            "entityType": "profile",
            "entityUuid": CONTRIBUTOR,
            "createdBy": CONTRIBUTOR,
        }
    ]
    assert "Ana Reyes" not in repr(db.audit_rows)


def test_patch_me_does_not_require_current_consent():
    client, db = _make_app()
    db.current_notice_uuid = NOTICE_V2  # Ana's v1 Consent is now outdated.

    response = client.patch("/v1/me", headers=_auth(), json={"attributionPreference": "anonymous"})

    assert response.status_code == 200
    assert response.get_json()["data"]["consentCurrent"] is False
    assert db.profiles[CONTRIBUTOR]["publicAttributionEnabled"] is False


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"role": "administrator"},
        {"consentGivenAt": "2026-12-01T00:00:00Z"},
        {"consentNoticeUuid": NOTICE_V2},
        {"displayName": "Ana", "publicAttributionEnabled": False},
        {"displayName": "   "},
        {"displayName": "x" * 41},
        {"displayName": "Ana\nReyes"},
        {"displayName": "Ana\u0007"},
        {"displayName": "Ana Reyes"},
        {"displayName": 5},
        {"displayName": None},
        {"attributionPreference": "public"},
        {"attributionPreference": True},
        [],
    ],
)
def test_invalid_profile_updates_change_nothing(body):
    client, db = _make_app()
    before = copy.deepcopy(db.profiles[CONTRIBUTOR])

    response = client.patch("/v1/me", headers=_auth(), json=body)

    assert response.status_code == 400
    assert _op_code(response) == OperationCode.VALIDATION_ERROR.value
    assert db.update_calls == []
    assert db.audit_rows == []
    assert db.profiles[CONTRIBUTOR] == before


def test_patch_me_for_a_profile_removed_after_sign_in_returns_401():
    db = FakeDatabase()
    db.profiles[ARCHIVED] = _profile(ARCHIVED, "Gone")
    client, _ = _make_app(db)
    original_update = db.update

    def update_after_archive(table, values, *, filters):
        db.profiles[ARCHIVED]["archivedAt"] = "2026-12-08T00:00:00+00:00"
        return original_update(table, values, filters=filters)

    db.update = update_after_archive  # type: ignore[method-assign]

    response = client.patch("/v1/me", headers=_auth("archived-token"), json={"displayName": "New"})

    assert response.status_code == 401
    assert db.audit_rows == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ana", "Ana"),
        ("  Ana  ", "Ana"),
        ("x" * 40, "x" * 40),
        ("Niño Dela Cruz", "Niño Dela Cruz"),
        ("María 🦅", "María 🦅"),
    ],
)
def test_display_name_is_trimmed_and_allows_1_to_40_characters(raw, expected):
    assert parse_display_name(raw) == expected


# ---- Audit finding B: database consent refusal is 403, not 503 ---------------


def _postgrest_error(code: str, message: str):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"code": code, "message": message, "details": None, "hint": None},
            request=request,
        )

    return handler


def _real_db(handler) -> SupabaseDatabase:
    return SupabaseDatabase(
        settings=Settings(
            supabase_url="https://sentinel.supabase.co",
            supabase_service_role_key="sb_secret_test",
        ),
        transport=httpx.MockTransport(handler),
    )


def _app_with_insert_route(db: SupabaseDatabase):
    app = create_app(Settings(), verifier=_verifier, db=db)

    @app.post("/test/observations")
    def insert_observation():
        db.insert("observation", {"uuid": MISSING_OBSERVATION})
        return {"data": None}

    return app.test_client()


def test_database_consent_refusal_returns_non_retryable_403():
    db = _real_db(
        _postgrest_error("42501", "Consent to the current Privacy Notice is required")
    )
    client = _app_with_insert_route(db)

    response = client.post("/test/observations")

    assert response.status_code == 403
    assert response.status_code != 503
    assert _op_code(response) == OperationCode.CONSENT_REQUIRED.value
    assert "Retry-After" not in response.headers


def test_other_insufficient_privilege_errors_stay_503():
    db = _real_db(_postgrest_error("42501", "permission denied for table observation"))
    client = _app_with_insert_route(db)

    response = client.post("/test/observations")

    assert response.status_code == 503
    assert _op_code(response) == OperationCode.DATABASE_UNAVAILABLE.value


def test_consent_rejection_is_still_a_database_error():
    # Existing `except DatabaseError` handlers keep working.
    assert issubclass(ConsentRejectedByDatabaseError, DatabaseError)
