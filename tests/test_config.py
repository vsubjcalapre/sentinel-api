from __future__ import annotations

import base64
import json

import pytest

from sentinel_api.config import (
    CronConfig,
    DEFAULT_SUPABASE_JWT_AUDIENCE,
    GeminiConfig,
    JwtVerificationConfig,
    Settings,
    StorageConfig,
    SupabaseConfig,
)


def _make_jwt(role: str) -> str:
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode())
        .rstrip(b"=")
        .decode()
    )
    payload = (
        base64.urlsafe_b64encode(json.dumps({"role": role}).encode())
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{payload}.signature"


def test_empty_environment_is_fail_safe_for_health_only_startup():
    settings = Settings.from_environment({})

    assert settings.cors_allowed_origins == frozenset()
    assert settings.supabase_url is None
    assert settings.supabase_service_role_key is None
    assert settings.supabase_jwks_url is None
    assert settings.supabase_jwt_secret is None
    assert settings.supabase_jwt_audience == DEFAULT_SUPABASE_JWT_AUDIENCE
    assert settings.storage_bucket is None
    assert settings.gemini_api_key is None
    assert settings.cron_secret is None
    assert settings.effective_supabase_jwks_url is None


def test_full_environment_parses_and_builds_adapter_configs():
    service_jwt = _make_jwt("service_role")
    settings = Settings.from_environment(
        {
            "CORS_ALLOWED_ORIGINS": "https://Biomap.Example/, http://localhost:3000",
            "SUPABASE_URL": "https://project.supabase.co/",
            "SUPABASE_SERVICE_ROLE_KEY": service_jwt,
            "SUPABASE_JWKS_URL": "https://project.supabase.co/auth/v1/.well-known/jwks.json",
            "SUPABASE_JWT_SECRET": "legacy-hs256-secret",
            "SUPABASE_JWT_AUDIENCE": "custom-audience",
            "STORAGE_BUCKET": "observation-media",
            "GEMINI_API_KEY": "AIza-test-key",
            "CRON_SECRET": "cron-secret-value",
        }
    )

    assert settings.cors_allowed_origins == frozenset(
        {"https://biomap.example", "http://localhost:3000"}
    )
    assert settings.require_supabase() == SupabaseConfig(
        url="https://project.supabase.co",
        service_role_key=service_jwt,
    )
    assert settings.require_jwt_verification() == JwtVerificationConfig(
        jwks_url="https://project.supabase.co/auth/v1/.well-known/jwks.json",
        jwt_secret="legacy-hs256-secret",
        audience="custom-audience",
        issuer="https://project.supabase.co/auth/v1",
    )
    assert settings.require_storage() == StorageConfig(bucket="observation-media")
    assert settings.require_gemini() == GeminiConfig(api_key="AIza-test-key")
    assert settings.require_cron() == CronConfig(secret="cron-secret-value")


def test_supabase_key_fallback_and_precedence():
    fallback = Settings.from_environment(
        {
            "SUPABASE_URL": "https://project.supabase.co",
            "SUPABASE_KEY": "sb_secret_fallback",
        }
    )
    assert fallback.require_supabase().service_role_key == "sb_secret_fallback"

    preferred = Settings.from_environment(
        {
            "SUPABASE_URL": "https://project.supabase.co",
            "SUPABASE_KEY": "sb_secret_fallback",
            "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_primary",
        }
    )
    assert preferred.require_supabase().service_role_key == "sb_secret_primary"


def test_jwks_url_derives_from_supabase_url_when_not_explicit():
    settings = Settings.from_environment(
        {"SUPABASE_URL": "https://project.supabase.co/"}
    )

    assert (
        settings.effective_supabase_jwks_url
        == "https://project.supabase.co/auth/v1/.well-known/jwks.json"
    )
    assert settings.require_jwt_verification() == JwtVerificationConfig(
        jwks_url="https://project.supabase.co/auth/v1/.well-known/jwks.json",
        jwt_secret=None,
        audience="authenticated",
        issuer="https://project.supabase.co/auth/v1",
    )


def test_jwt_verification_succeeds_with_secret_only():
    settings = Settings.from_environment({"SUPABASE_JWT_SECRET": "hs256-secret"})

    assert settings.require_jwt_verification() == JwtVerificationConfig(
        jwks_url=None,
        jwt_secret="hs256-secret",
        audience="authenticated",
    )


def test_adapter_validators_fail_with_plain_errors_when_missing():
    settings = Settings.from_environment({})

    with pytest.raises(
        ValueError, match="SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required"
    ):
        settings.require_supabase()

    with pytest.raises(
        ValueError,
        match=r"SUPABASE_JWKS_URL \(or SUPABASE_URL\) or SUPABASE_JWT_SECRET is required",
    ):
        settings.require_jwt_verification()

    with pytest.raises(ValueError, match="STORAGE_BUCKET is required"):
        settings.require_storage()

    with pytest.raises(ValueError, match="GEMINI_API_KEY is required"):
        settings.require_gemini()

    with pytest.raises(ValueError, match="CRON_SECRET is required"):
        settings.require_cron()


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"CORS_ALLOWED_ORIGINS": "*"}, "CORS_ALLOWED_ORIGINS"),
        ({"SUPABASE_URL": "ftp://project.supabase.co"}, "SUPABASE_URL"),
        ({"SUPABASE_URL": "https://project.supabase.co/rest/v1"}, "SUPABASE_URL"),
        (
            {"SUPABASE_SERVICE_ROLE_KEY": "sb_publishable_public"},
            "SUPABASE_SERVICE_ROLE_KEY must be a Supabase service-role key",
        ),
        (
            {"SUPABASE_SERVICE_ROLE_KEY": "sb_secret_"},
            "SUPABASE_SERVICE_ROLE_KEY must be a Supabase service-role key",
        ),
        (
            {"SUPABASE_SERVICE_ROLE_KEY": ".eyJyb2xlIjoic2VydmljZV9yb2xlIn0."},
            "SUPABASE_SERVICE_ROLE_KEY must be a Supabase service-role key",
        ),
        (
            {"SUPABASE_SERVICE_ROLE_KEY": _make_jwt("anon")},
            "SUPABASE_SERVICE_ROLE_KEY must be a Supabase service-role key",
        ),
        (
            {"SUPABASE_KEY": "not-a-server-key"},
            "SUPABASE_KEY must be a Supabase service-role key",
        ),
        ({"SUPABASE_JWKS_URL": "not-a-url"}, "SUPABASE_JWKS_URL"),
        ({"SUPABASE_JWT_AUDIENCE": "two words"}, "SUPABASE_JWT_AUDIENCE"),
        ({"STORAGE_BUCKET": "Invalid Bucket"}, "STORAGE_BUCKET"),
        ({"STORAGE_BUCKET": "../escape"}, "STORAGE_BUCKET"),
        ({"GEMINI_API_KEY": "has space"}, "GEMINI_API_KEY"),
        ({"CRON_SECRET": "has space"}, "CRON_SECRET"),
    ],
)
def test_invalid_provided_values_fail_fast(env, message):
    with pytest.raises(ValueError, match=message):
        Settings.from_environment(env)


def test_secret_fields_are_masked_in_repr():
    settings = Settings.from_environment(
        {
            "SUPABASE_URL": "https://project.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_super_sensitive",
            "SUPABASE_JWT_SECRET": "jwt-super-sensitive",
            "GEMINI_API_KEY": "gemini-super-sensitive",
            "CRON_SECRET": "cron-super-sensitive",
        }
    )

    rendered = " ".join(
        [
            repr(settings),
            repr(settings.require_supabase()),
            repr(settings.require_jwt_verification()),
            repr(settings.require_gemini()),
            repr(settings.require_cron()),
        ]
    )

    for secret in (
        "sb_secret_super_sensitive",
        "jwt-super-sensitive",
        "gemini-super-sensitive",
        "cron-super-sensitive",
    ):
        assert secret not in rendered


def test_direct_settings_construction_is_validated_by_require_methods():
    with pytest.raises(ValueError, match="SUPABASE_URL"):
        Settings(
            supabase_url="ftp://project.supabase.co",
            supabase_service_role_key="sb_secret_valid",
        ).require_supabase()

    with pytest.raises(ValueError, match="SUPABASE_JWKS_URL"):
        Settings(supabase_jwks_url="not-a-url").require_jwt_verification()

    with pytest.raises(ValueError, match="SUPABASE_JWT_AUDIENCE"):
        Settings(
            supabase_jwt_secret="secret",
            supabase_jwt_audience="bad audience",
        ).require_jwt_verification()

    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        Settings(gemini_api_key="has space").require_gemini()

    with pytest.raises(ValueError, match="CRON_SECRET"):
        Settings(cron_secret="has space").require_cron()


def test_public_web_base_url_is_optional_and_normalized():
    assert Settings.from_environment({}).public_web_base_url is None
    assert Settings.from_environment({"PUBLIC_WEB_BASE_URL": "  "}).public_web_base_url is None
    settings = Settings.from_environment({"PUBLIC_WEB_BASE_URL": "https://biomap.example/"})
    assert settings.public_web_base_url == "https://biomap.example"


@pytest.mark.parametrize(
    "value",
    ["biomap.example", "ftp://biomap.example", "https://biomap.example/app", "https://u:p@biomap.example"],
)
def test_public_web_base_url_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="PUBLIC_WEB_BASE_URL"):
        Settings.from_environment({"PUBLIC_WEB_BASE_URL": value})
