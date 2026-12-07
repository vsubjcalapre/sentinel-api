from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app import create_app
from sentinel_api.auth import (
    AuthenticatedUser,
    InvalidBearerToken,
    UserRole,
    authenticate_bearer_token,
    current_user,
    require_auth,
    require_current_consent,
    require_role,
)
from sentinel_api.config import Settings
from sentinel_api.envelope import make_envelope
from sentinel_api.jwt_verifier import Session, SupabaseJwtVerifier
from sentinel_api.operation_codes import OperationCode

SUPABASE_URL = "https://sentinel.supabase.co"
JWKS_URL = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
ISSUER = f"{SUPABASE_URL}/auth/v1"


def _make_ec_keypair(kid: str = "ec-key-1") -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return private_key, jwk_dict


def _make_rsa_keypair(kid: str = "rsa-key-1") -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def _sign_token(
    key: Any,
    *,
    alg: str = "ES256",
    kid: str | None = "ec-key-1",
    sub: str | None = "11111111-1111-4111-8111-111111111111",
    aud: str | None = "authenticated",
    iss: str | None = ISSUER,
    exp_offset: int | None = 300,
) -> str:
    payload: dict[str, Any] = {}
    if sub is not None:
        payload["sub"] = sub
    if aud is not None:
        payload["aud"] = aud
    if iss is not None:
        payload["iss"] = iss
    if exp_offset is not None:
        payload["exp"] = int(time.time()) + exp_offset
    headers = {"kid": kid} if kid is not None else None
    return jwt.encode(payload, key, algorithm=alg, headers=headers)


def test_jwt_verifier_verifies_es256_via_cached_jwks_and_rate_limits_unknown_kid():
    key1, jwk1 = _make_ec_keypair("key-1")
    key2, jwk2 = _make_ec_keypair("key-2")
    now = 100.0
    fetch_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        assert str(request.url) == JWKS_URL
        keys = [jwk1] if fetch_count == 1 else [jwk1, jwk2]
        return httpx.Response(200, json={"keys": keys}, request=request)

    verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL),
        transport=httpx.MockTransport(handler),
        min_refresh_interval_seconds=30.0,
        clock=lambda: now,
    )

    token1 = _sign_token(key1, alg="ES256", kid="key-1")
    session1 = authenticate_bearer_token(f"Bearer {token1}", verifier)
    assert session1 == Session(
        access_token=token1,
        account_uuid="11111111-1111-4111-8111-111111111111",
    )
    assert fetch_count == 1

    # Second call uses cached JWKS without another HTTP request.
    assert authenticate_bearer_token(f"Bearer {token1}", verifier) == session1
    assert fetch_count == 1

    # Unknown kid within cooldown does NOT trigger outbound JWKS spam.
    key3, _ = _make_ec_keypair("key-3")
    token3 = _sign_token(key3, alg="ES256", kid="key-3")
    with pytest.raises(InvalidBearerToken):
        authenticate_bearer_token(f"Bearer {token3}", verifier)
    assert fetch_count == 1

    # Once cooldown elapses, unknown kid refreshes JWKS once and succeeds with rotated key.
    now = 131.0
    token2 = _sign_token(key2, alg="ES256", kid="key-2")
    session2 = authenticate_bearer_token(f"Bearer {token2}", verifier)
    assert session2.account_uuid == "11111111-1111-4111-8111-111111111111"
    assert fetch_count == 2

    # Repeated unknown kid immediately after refresh is blocked by cooldown (0 extra hops).
    with pytest.raises(InvalidBearerToken):
        authenticate_bearer_token(f"Bearer {token3}", verifier)
    assert fetch_count == 2


def test_jwt_verifier_supports_rs256_and_hs256_when_secret_configured():
    rsa_key, rsa_jwk = _make_rsa_keypair("rsa-1")
    secret = "super-secret-hs256-key-32-bytes!!"

    verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL, supabase_jwt_secret=secret),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"keys": [rsa_jwk]}, request=req)
        ),
    )

    rsa_token = _sign_token(rsa_key, alg="RS256", kid="rsa-1")
    assert authenticate_bearer_token(f"Bearer {rsa_token}", verifier).account_uuid == (
        "11111111-1111-4111-8111-111111111111"
    )

    hs_token = _sign_token(secret, alg="HS256", kid=None)
    assert authenticate_bearer_token(f"Bearer {hs_token}", verifier).account_uuid == (
        "11111111-1111-4111-8111-111111111111"
    )

    # HS256-only configuration (no SUPABASE_URL or SUPABASE_JWKS_URL).
    hs_only_verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_jwt_secret=secret),
    )
    assert authenticate_bearer_token(f"Bearer {hs_token}", hs_only_verifier).account_uuid == (
        "11111111-1111-4111-8111-111111111111"
    )
    with pytest.raises(InvalidBearerToken):
        authenticate_bearer_token(f"Bearer {rsa_token}", hs_only_verifier)

    # Without SUPABASE_JWT_SECRET, HS256 must be rejected.
    jwks_only_verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"keys": [rsa_jwk]}, request=req)
        ),
    )
    with pytest.raises(InvalidBearerToken):
        authenticate_bearer_token(f"Bearer {hs_token}", jwks_only_verifier)


def test_jwt_verifier_rejects_expired_wrong_claims_unsupported_algs_and_jwks_failures():
    ec_key, ec_jwk = _make_ec_keypair("ec-1")
    secret = "super-secret-hs256-key-32-bytes!!"

    verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL, supabase_jwt_secret=secret),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"keys": [ec_jwk]}, request=req)
        ),
    )

    bad_tokens = [
        "not-a-jwt",
        _sign_token(ec_key, alg="ES256", kid="ec-1", exp_offset=-60),
        _sign_token(ec_key, alg="ES256", kid="ec-1", exp_offset=None),
        _sign_token(ec_key, alg="ES256", kid="ec-1", aud="wrong-aud"),
        _sign_token(ec_key, alg="ES256", kid="ec-1", aud=None),
        _sign_token(ec_key, alg="ES256", kid="ec-1", iss="https://evil.example/auth/v1"),
        _sign_token(ec_key, alg="ES256", kid="ec-1", iss=None),
        _sign_token(ec_key, alg="ES256", kid="ec-1", sub=None),
        _sign_token(ec_key, alg="ES256", kid="ec-1", sub="   "),
        _sign_token(ec_key, alg="ES256", kid=None),
        _sign_token("super-secret-hs384-key-that-is-at-least-48-bytes-long!!", alg="HS384", kid=None),
        jwt.encode(
            {"sub": "11111111-1111-4111-8111-111111111111", "aud": "authenticated", "iss": ISSUER, "exp": int(time.time()) + 300},
            "",
            algorithm="none",
        ),
    ]
    for token in bad_tokens:
        with pytest.raises(InvalidBearerToken):
            authenticate_bearer_token(f"Bearer {token}", verifier)

    # Explicit SUPABASE_JWKS_URL without SUPABASE_URL derives exact issuer from JWKS URL.
    jwks_url_only = SupabaseJwtVerifier(
        settings=Settings(supabase_jwks_url=JWKS_URL),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"keys": [ec_jwk]}, request=req)
        ),
    )
    valid_token = _sign_token(ec_key, alg="ES256", kid="ec-1")
    assert authenticate_bearer_token(f"Bearer {valid_token}", jwks_url_only).account_uuid == (
        "11111111-1111-4111-8111-111111111111"
    )
    for bad_iss in (None, "https://other-project.supabase.co/auth/v1"):
        with pytest.raises(InvalidBearerToken):
            authenticate_bearer_token(
                f"Bearer {_sign_token(ec_key, alg='ES256', kid='ec-1', iss=bad_iss)}",
                jwks_url_only,
            )

    # Failing JWKS endpoint fails closed without leaking upstream error details.
    failing_verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(500, json={"error": "upstream secret detail"}, request=req)
        ),
    )
    with pytest.raises(InvalidBearerToken) as err:
        authenticate_bearer_token(f"Bearer {valid_token}", failing_verifier)
    assert "upstream secret detail" not in str(err.value)


def test_jwt_verifier_refreshes_jwks_after_cache_ttl_expires():
    ec_key, ec_jwk = _make_ec_keypair("ec-1")
    now = 100.0
    fetch_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, json={"keys": [ec_jwk]}, request=request)

    verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL),
        transport=httpx.MockTransport(handler),
        cache_ttl_seconds=60.0,
        clock=lambda: now,
    )
    token = _sign_token(ec_key, alg="ES256", kid="ec-1")

    authenticate_bearer_token(f"Bearer {token}", verifier)
    assert fetch_count == 1

    now = 159.0
    authenticate_bearer_token(f"Bearer {token}", verifier)
    assert fetch_count == 1

    now = 161.0
    authenticate_bearer_token(f"Bearer {token}", verifier)
    assert fetch_count == 2


def test_jwt_verifier_retries_immediately_after_cold_start_jwks_failure():
    ec_key, ec_jwk = _make_ec_keypair("ec-1")
    now = 100.0
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": "temporary"}, request=request)
        return httpx.Response(200, json={"keys": [ec_jwk]}, request=request)

    verifier = SupabaseJwtVerifier(
        settings=Settings(supabase_url=SUPABASE_URL),
        transport=httpx.MockTransport(handler),
        min_refresh_interval_seconds=30.0,
        clock=lambda: now,
    )
    token = _sign_token(ec_key, alg="ES256", kid="ec-1")

    # First attempt fails on transient 503.
    with pytest.raises(InvalidBearerToken):
        authenticate_bearer_token(f"Bearer {token}", verifier)

    # Next request 1s later retries immediately because cache is still empty.
    now = 101.0
    assert authenticate_bearer_token(f"Bearer {token}", verifier).account_uuid == (
        "11111111-1111-4111-8111-111111111111"
    )
    assert attempts == 2


class _FakeDatabase:
    def __init__(
        self,
        *,
        profiles: dict[str, dict[str, Any]],
        current_notice_uuid: str | None = "notice-v1",
    ) -> None:
        self._profiles = profiles
        self._current_notice_uuid = current_notice_uuid
        self.profile_lookups = 0
        self.notice_lookups = 0

    def get_by_uuid(self, table: str, row_uuid: str, *, columns=None):
        assert table == "profile"
        self.profile_lookups += 1
        return self._profiles.get(row_uuid)

    def current_privacy_notice_uuid(self) -> str | None:
        self.notice_lookups += 1
        return self._current_notice_uuid


def _make_profile(
    account_uuid: str,
    *,
    role: str = "contributor",
    display_name: str = "Ana",
    consent_notice_uuid: str | None = "notice-v1",
    consent_given_at: str | None = "2026-12-01T00:00:00Z",
    license_accepted_at: str | None = "2026-12-01T00:00:00Z",
    archived_at: str | None = None,
) -> dict[str, Any]:
    return {
        "uuid": account_uuid,
        "displayName": display_name,
        "role": role,
        "publicAttributionEnabled": True,
        "consentNoticeUuid": consent_notice_uuid,
        "consentGivenAt": consent_given_at,
        "licenseAcceptedAt": license_accepted_at,
        "archivedAt": archived_at,
    }


def _make_guard_app(
    *,
    profiles: dict[str, dict[str, Any]],
    current_notice_uuid: str | None = "notice-v1",
    configured: bool = True,
):
    secret = "super-secret-hs256-key-32-bytes!!"
    settings = (
        Settings(supabase_url=SUPABASE_URL, supabase_jwt_secret=secret)
        if configured
        else Settings()
    )
    fake_db = _FakeDatabase(profiles=profiles, current_notice_uuid=current_notice_uuid)
    app = create_app(settings, db=fake_db)

    @app.get("/test/me")
    @require_auth
    def me():
        user = current_user()
        assert isinstance(user, AuthenticatedUser)
        return make_envelope(
            {"accountUuid": user.account_uuid, "role": user.role.value},
            OperationCode.HEALTH_OK,
        )

    @app.post("/test/observations")
    @require_auth
    @require_current_consent
    def create_observation():
        user = current_user()
        return make_envelope({"createdBy": user.account_uuid}, OperationCode.HEALTH_OK)

    @app.post("/test/observations-direct")
    @require_current_consent
    def create_observation_direct():
        return make_envelope({"createdBy": current_user().account_uuid}, OperationCode.HEALTH_OK)

    @app.post("/test/review")
    @require_role(UserRole.REVIEWER, UserRole.ADMINISTRATOR)
    def review_action():
        return make_envelope({"role": current_user().role.value}, OperationCode.HEALTH_OK)

    @app.post("/test/review-with-consent")
    @require_role(UserRole.REVIEWER, UserRole.ADMINISTRATOR)
    @require_current_consent
    def review_action_with_consent():
        return make_envelope({"role": current_user().role.value}, OperationCode.HEALTH_OK)

    @app.get("/test/reports")
    @require_role(UserRole.ADMINISTRATOR)
    def administrator_reports():
        return make_envelope({"role": current_user().role.value}, OperationCode.HEALTH_OK)

    return app, fake_db, secret


def test_require_auth_enforces_token_and_profile_existence_and_archived_status():
    acct = "11111111-1111-4111-8111-111111111111"
    archived_acct = "22222222-2222-4222-8222-222222222222"
    erased_acct = "33333333-3333-4333-8333-333333333333"
    app, fake_db, secret = _make_guard_app(
        profiles={
            acct: _make_profile(acct, display_name=""),
            archived_acct: _make_profile(
                archived_acct,
                display_name="Archived",
                consent_notice_uuid=None,
                consent_given_at=None,
                license_accepted_at=None,
                archived_at="2026-12-02T00:00:00Z",
            ),
        }
    )
    client = app.test_client()

    # Missing token -> 401 AUTH_REQUIRED (including direct @require_role / @require_current_consent)
    for method, path in (
        ("GET", "/test/me"),
        ("POST", "/test/review"),
        ("POST", "/test/observations-direct"),
    ):
        res_missing = client.open(path, method=method)
        assert res_missing.status_code == 401
        assert res_missing.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value

    # Invalid & expired tokens -> 401 AUTH_REQUIRED
    for bad_token in ("invalid.jwt.token", _sign_token(secret, alg="HS256", kid=None, sub=acct, exp_offset=-60)):
        res_bad = client.get("/test/me", headers={"Authorization": f"Bearer {bad_token}"})
        assert res_bad.status_code == 401
        assert res_bad.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value

    # Valid token, active profile (even with empty displayName) -> 200 (1 profile query, 0 notice queries)
    valid_token = _sign_token(secret, alg="HS256", kid=None, sub=acct)
    res_ok = client.get("/test/me", headers={"Authorization": f"Bearer {valid_token}"})
    assert res_ok.status_code == 200
    assert res_ok.get_json()["data"] == {"accountUuid": acct, "role": "contributor"}
    assert fake_db.profile_lookups == 1
    assert fake_db.notice_lookups == 0

    # Valid token, missing profile (post-Erasure) -> 401 AUTH_REQUIRED
    erased_token = _sign_token(secret, alg="HS256", kid=None, sub=erased_acct)
    res_erased = client.get("/test/me", headers={"Authorization": f"Bearer {erased_token}"})
    assert res_erased.status_code == 401
    assert res_erased.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value

    # Valid token, archived profile -> 401 AUTH_REQUIRED
    archived_token = _sign_token(secret, alg="HS256", kid=None, sub=archived_acct)
    res_archived = client.get("/test/me", headers={"Authorization": f"Bearer {archived_token}"})
    assert res_archived.status_code == 401
    assert res_archived.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value

    # Unconfigured auth fails closed with 503 AUTH_NOT_CONFIGURED
    unconfigured_app, _, _ = _make_guard_app(profiles={}, configured=False)
    res_unconf = unconfigured_app.test_client().get(
        "/test/me", headers={"Authorization": f"Bearer {valid_token}"}
    )
    assert res_unconf.status_code == 503
    assert res_unconf.get_json()["feedback"]["opCode"] == OperationCode.AUTH_NOT_CONFIGURED.value


def test_require_role_enforces_explicit_canonical_roles():
    contrib = "11111111-1111-4111-8111-111111111111"
    reviewer = "22222222-2222-4222-8222-222222222222"
    administrator = "33333333-3333-4333-8333-333333333333"
    app, _, secret = _make_guard_app(
        profiles={
            contrib: _make_profile(contrib, role="contributor", display_name="C"),
            reviewer: _make_profile(reviewer, role="reviewer", display_name="R"),
            administrator: _make_profile(administrator, role="administrator", display_name="A"),
        }
    )
    client = app.test_client()

    contrib_tok = _sign_token(secret, alg="HS256", kid=None, sub=contrib)
    reviewer_tok = _sign_token(secret, alg="HS256", kid=None, sub=reviewer)
    administrator_tok = _sign_token(secret, alg="HS256", kid=None, sub=administrator)

    assert client.post("/test/review", headers={"Authorization": f"Bearer {contrib_tok}"}).status_code == 403
    assert client.post("/test/review", headers={"Authorization": f"Bearer {contrib_tok}"}).get_json()["feedback"]["opCode"] == OperationCode.FORBIDDEN.value
    assert client.post("/test/review", headers={"Authorization": f"Bearer {reviewer_tok}"}).status_code == 200
    assert client.post("/test/review", headers={"Authorization": f"Bearer {administrator_tok}"}).status_code == 200

    assert client.get("/test/reports", headers={"Authorization": f"Bearer {reviewer_tok}"}).status_code == 403
    assert client.get("/test/reports", headers={"Authorization": f"Bearer {administrator_tok}"}).status_code == 200

    with pytest.raises(ValueError):
        require_role()
    with pytest.raises(ValueError):
        require_role("administrator")  # type: ignore[arg-type]  # raw strings rejected


def test_require_current_consent_gates_writes_and_avoids_duplicate_profile_lookup():
    consented = "11111111-1111-4111-8111-111111111111"
    stale = "22222222-2222-4222-8222-222222222222"
    no_consent = "33333333-3333-4333-8333-333333333333"
    partial_consent = "44444444-4444-4444-8444-444444444444"
    consented_reviewer = "55555555-5555-4555-8555-555555555555"
    app, fake_db, secret = _make_guard_app(
        profiles={
            consented: _make_profile(consented, consent_notice_uuid="notice-v2"),
            stale: _make_profile(stale, display_name="Ben", consent_notice_uuid="notice-v1"),
            no_consent: _make_profile(
                no_consent,
                display_name="Cal",
                consent_notice_uuid=None,
                consent_given_at=None,
                license_accepted_at=None,
            ),
            partial_consent: _make_profile(
                partial_consent,
                display_name="Dan",
                consent_notice_uuid="notice-v2",
                license_accepted_at=None,
            ),
            consented_reviewer: _make_profile(
                consented_reviewer,
                role="reviewer",
                display_name="Rev",
                consent_notice_uuid="notice-v2",
            ),
        },
        current_notice_uuid="notice-v2",
    )
    client = app.test_client()

    consented_tok = _sign_token(secret, alg="HS256", kid=None, sub=consented)
    stale_tok = _sign_token(secret, alg="HS256", kid=None, sub=stale)
    no_consent_tok = _sign_token(secret, alg="HS256", kid=None, sub=no_consent)
    partial_tok = _sign_token(secret, alg="HS256", kid=None, sub=partial_consent)
    reviewer_tok = _sign_token(secret, alg="HS256", kid=None, sub=consented_reviewer)

    res_ok = client.post("/test/observations", headers={"Authorization": f"Bearer {consented_tok}"})
    assert res_ok.status_code == 200
    # Stacked @require_auth + @require_current_consent must only fetch profile once!
    assert fake_db.profile_lookups == 1
    assert fake_db.notice_lookups == 1

    # Composed @require_role + @require_current_consent also fetches profile once.
    res_composed = client.post(
        "/test/review-with-consent",
        headers={"Authorization": f"Bearer {reviewer_tok}"},
    )
    assert res_composed.status_code == 200
    assert fake_db.profile_lookups == 2
    assert fake_db.notice_lookups == 2

    for blocked_tok in (stale_tok, no_consent_tok, partial_tok):
        res = client.post("/test/observations", headers={"Authorization": f"Bearer {blocked_tok}"})
        assert res.status_code == 403
        assert res.get_json()["feedback"]["opCode"] == OperationCode.CONSENT_REQUIRED.value

    # If no active Privacy Notice exists in DB, consent gate fails closed.
    no_notice_app, _, secret2 = _make_guard_app(
        profiles={consented: _make_profile(consented, consent_notice_uuid="notice-v2")},
        current_notice_uuid=None,
    )
    tok2 = _sign_token(secret2, alg="HS256", kid=None, sub=consented)
    res_no_notice = no_notice_app.test_client().post(
        "/test/observations", headers={"Authorization": f"Bearer {tok2}"}
    )
    assert res_no_notice.status_code == 403
    assert res_no_notice.get_json()["feedback"]["opCode"] == OperationCode.CONSENT_REQUIRED.value
