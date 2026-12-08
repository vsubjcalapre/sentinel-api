from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import SplitResult, urlsplit

DEFAULT_SUPABASE_JWT_AUDIENCE = "authenticated"
_BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}\Z")


def is_service_role_key(key: str) -> bool:
    if key.startswith("sb_publishable_"):
        return False
    if key.startswith("sb_secret_"):
        return len(key) > len("sb_secret_")

    parts = key.split(".")
    if len(parts) != 3 or not all(parts):
        return False
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims: Any = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, json.JSONDecodeError):
        return False
    return isinstance(claims, dict) and claims.get("role") == "service_role"


def _validate_http_url(
    url: str,
    *,
    allow_path: bool,
    error_message: str,
) -> SplitResult:
    parsed = urlsplit(url)
    invalid_path = (not allow_path) and parsed.path not in {"", "/"}
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or invalid_path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(error_message)
    return parsed


def _parse_origins(value: str) -> frozenset[str]:
    origins: set[str] = set()
    for candidate in value.split(","):
        origin = candidate.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ValueError("CORS_ALLOWED_ORIGINS must contain only explicit origins")
        parsed = _validate_http_url(
            origin,
            allow_path=False,
            error_message="CORS_ALLOWED_ORIGINS must contain only explicit origins",
        )
        origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
    return frozenset(origins)


def _parse_optional_url(
    value: str | None,
    *,
    name: str,
    allow_path: bool = False,
) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    kind = "HTTP(S) URL" if allow_path else "HTTP(S) base URL"
    _validate_http_url(
        cleaned,
        allow_path=allow_path,
        error_message=f"{name} must be a valid {kind}",
    )
    return cleaned.rstrip("/") if not allow_path else cleaned


def _parse_optional_secret(
    value: str | None,
    *,
    name: str,
    allow_whitespace: bool = False,
) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not allow_whitespace and any(character.isspace() for character in cleaned):
        raise ValueError(f"{name} must not contain whitespace")
    return cleaned


def _parse_optional_service_role_key(
    value: str | None,
    *,
    name: str,
) -> str | None:
    cleaned = _parse_optional_secret(value, name=name)
    if cleaned is None:
        return None
    if not is_service_role_key(cleaned):
        raise ValueError(f"{name} must be a Supabase service-role key")
    return cleaned


def _parse_optional_bucket(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if _BUCKET_NAME.fullmatch(cleaned) is None:
        raise ValueError("STORAGE_BUCKET must be a valid bucket name")
    return cleaned


def _parse_jwt_audience(value: str | None) -> str:
    return (
        _parse_optional_secret(value, name="SUPABASE_JWT_AUDIENCE")
        or DEFAULT_SUPABASE_JWT_AUDIENCE
    )


@dataclass(frozen=True)
class SupabaseConfig:
    url: str
    service_role_key: str = field(repr=False)


@dataclass(frozen=True)
class JwtVerificationConfig:
    jwks_url: str | None
    jwt_secret: str | None = field(default=None, repr=False)
    audience: str = DEFAULT_SUPABASE_JWT_AUDIENCE
    issuer: str | None = None


@dataclass(frozen=True)
class StorageConfig:
    bucket: str


@dataclass(frozen=True)
class GeminiConfig:
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class CronConfig:
    secret: str = field(repr=False)


@dataclass(frozen=True)
class Settings:
    cors_allowed_origins: frozenset[str] = frozenset()
    supabase_url: str | None = None
    supabase_service_role_key: str | None = field(default=None, repr=False)
    supabase_jwks_url: str | None = None
    supabase_jwt_secret: str | None = field(default=None, repr=False)
    supabase_jwt_audience: str = DEFAULT_SUPABASE_JWT_AUDIENCE
    storage_bucket: str | None = None
    gemini_api_key: str | None = field(default=None, repr=False)
    cron_secret: str | None = field(default=None, repr=False)
    public_web_base_url: str | None = None

    @property
    def effective_supabase_jwks_url(self) -> str | None:
        if self.supabase_jwks_url:
            return self.supabase_jwks_url
        if self.supabase_url:
            return f"{self.supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json"
        return None

    def require_supabase(self) -> SupabaseConfig:
        url = _parse_optional_url(
            self.supabase_url,
            name="SUPABASE_URL",
            allow_path=False,
        )
        key = _parse_optional_service_role_key(
            self.supabase_service_role_key,
            name="SUPABASE_SERVICE_ROLE_KEY",
        )
        missing = [
            name
            for name, value in (
                ("SUPABASE_URL", url),
                ("SUPABASE_SERVICE_ROLE_KEY", key),
            )
            if not value
        ]
        if missing:
            variables = " and ".join(missing)
            verb = "is" if len(missing) == 1 else "are"
            raise ValueError(f"{variables} {verb} required")
        assert url is not None
        assert key is not None
        return SupabaseConfig(url=url, service_role_key=key)

    def require_jwt_verification(self) -> JwtVerificationConfig:
        explicit_jwks = _parse_optional_url(
            self.supabase_jwks_url,
            name="SUPABASE_JWKS_URL",
            allow_path=True,
        )
        base_url = _parse_optional_url(
            self.supabase_url,
            name="SUPABASE_URL",
            allow_path=False,
        )
        if explicit_jwks:
            jwks_url: str | None = explicit_jwks
        else:
            jwks_url = (
                f"{base_url}/auth/v1/.well-known/jwks.json" if base_url else None
            )
        jwt_secret = _parse_optional_secret(
            self.supabase_jwt_secret,
            name="SUPABASE_JWT_SECRET",
            allow_whitespace=True,
        )
        if not jwks_url and not jwt_secret:
            raise ValueError(
                "SUPABASE_JWKS_URL (or SUPABASE_URL) or SUPABASE_JWT_SECRET is required"
            )
        issuer: str | None = None
        if base_url:
            issuer = f"{base_url}/auth/v1"
        elif jwks_url and jwks_url.endswith("/.well-known/jwks.json"):
            prefix = jwks_url[: -len("/.well-known/jwks.json")].rstrip("/")
            issuer = prefix or None
        audience = _parse_jwt_audience(self.supabase_jwt_audience)
        return JwtVerificationConfig(
            jwks_url=jwks_url,
            jwt_secret=jwt_secret,
            audience=audience,
            issuer=issuer,
        )

    def require_storage(self) -> StorageConfig:
        bucket = _parse_optional_bucket(self.storage_bucket)
        if not bucket:
            raise ValueError("STORAGE_BUCKET is required")
        return StorageConfig(bucket=bucket)

    def require_gemini(self) -> GeminiConfig:
        api_key = _parse_optional_secret(self.gemini_api_key, name="GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required")
        return GeminiConfig(api_key=api_key)

    def require_cron(self) -> CronConfig:
        secret = _parse_optional_secret(self.cron_secret, name="CRON_SECRET")
        if not secret:
            raise ValueError("CRON_SECRET is required")
        return CronConfig(secret=secret)

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env
        raw_service_role = source.get("SUPABASE_SERVICE_ROLE_KEY")
        if raw_service_role and raw_service_role.strip():
            service_role_key = _parse_optional_service_role_key(
                raw_service_role,
                name="SUPABASE_SERVICE_ROLE_KEY",
            )
        else:
            service_role_key = _parse_optional_service_role_key(
                source.get("SUPABASE_KEY"),
                name="SUPABASE_KEY",
            )

        return cls(
            cors_allowed_origins=_parse_origins(source.get("CORS_ALLOWED_ORIGINS", "")),
            supabase_url=_parse_optional_url(
                source.get("SUPABASE_URL"),
                name="SUPABASE_URL",
                allow_path=False,
            ),
            supabase_service_role_key=service_role_key,
            supabase_jwks_url=_parse_optional_url(
                source.get("SUPABASE_JWKS_URL"),
                name="SUPABASE_JWKS_URL",
                allow_path=True,
            ),
            supabase_jwt_secret=_parse_optional_secret(
                source.get("SUPABASE_JWT_SECRET"),
                name="SUPABASE_JWT_SECRET",
                allow_whitespace=True,
            ),
            supabase_jwt_audience=_parse_jwt_audience(
                source.get("SUPABASE_JWT_AUDIENCE")
            ),
            storage_bucket=_parse_optional_bucket(source.get("STORAGE_BUCKET")),
            gemini_api_key=_parse_optional_secret(
                source.get("GEMINI_API_KEY"),
                name="GEMINI_API_KEY",
            ),
            cron_secret=_parse_optional_secret(
                source.get("CRON_SECRET"),
                name="CRON_SECRET",
            ),
            public_web_base_url=_parse_optional_url(
                source.get("PUBLIC_WEB_BASE_URL"),
                name="PUBLIC_WEB_BASE_URL",
                allow_path=False,
            ),
        )
