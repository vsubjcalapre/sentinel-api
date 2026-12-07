from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, ParamSpec, TypeVar

import httpx
import jwt
from flask import current_app, g, request
from jwt import PyJWKSet

from sentinel_api.config import Settings
from sentinel_api.database import SupabaseDatabase
from sentinel_api.supabase_client import (
    DEFAULT_DB_TIMEOUT_SECONDS,
    build_gated_http_client,
    validate_timeout,
)
from sentinel_api.translation import USER_ROLE_API_TO_DB

logger = logging.getLogger(__name__)

DEFAULT_JWKS_TIMEOUT_SECONDS = DEFAULT_DB_TIMEOUT_SECONDS
DEFAULT_JWKS_CACHE_TTL_SECONDS = 300.0
MAX_JWKS_BYTES = 262_144  # 256 KB cap on JWKS payloads
_ASYMMETRIC_ALGORITHMS = frozenset({"ES256", "RS256"})
_SYMMETRIC_ALGORITHM = "HS256"
CANONICAL_ROLES = frozenset(USER_ROLE_API_TO_DB.keys())

_P = ParamSpec("_P")
_R = TypeVar("_R")


class MissingBearerToken(Exception):
    """Raised when a protected operation has no bearer token."""


class InvalidBearerToken(Exception):
    """Raised when a bearer token cannot be parsed or verified."""


class SessionAuthenticationNotConfigured(Exception):
    """Raised until the sign-in and token-verification flow is defined."""


class InsufficientRoleError(Exception):
    """Raised when an authenticated caller lacks the required role."""


class ConsentRequiredError(Exception):
    """Raised when a Contributor has not recorded current Contributor Consent."""


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    account_uuid: str


@dataclass(frozen=True)
class AuthenticatedUser:
    account_uuid: str
    role: str
    display_name: str
    public_attribution_enabled: bool
    consent_notice_uuid: str | None
    consent_given_at: str | None
    license_accepted_at: str | None
    access_token: str = field(repr=False)

    def has_consent_for(self, notice_uuid: str | None) -> bool:
        return (
            bool(notice_uuid)
            and self.consent_notice_uuid == notice_uuid
            and self.consent_given_at is not None
            and self.license_accepted_at is not None
        )


SessionVerifier = Callable[[str], Session | None]


class SupabaseJwtVerifier:
    """Verifies Supabase JWTs locally via cached JWKS (ES256/RS256) or optional HS256 secret."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_JWKS_TIMEOUT_SECONDS,
        cache_ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._timeout = validate_timeout(timeout)
        if cache_ttl_seconds <= 0:
            raise ValueError("cache_ttl_seconds must be positive")
        self._cache_ttl = float(cache_ttl_seconds)
        self._clock = clock

        resolved_settings = settings or Settings.from_environment()
        jwt_config = resolved_settings.require_jwt_verification()
        self._jwks_url = jwt_config.jwks_url
        self._jwt_secret = jwt_config.jwt_secret
        self._audience = jwt_config.audience
        self._issuer = (
            f"{resolved_settings.supabase_url.rstrip('/')}/auth/v1"
            if resolved_settings.supabase_url
            else None
        )

        self._client = (
            build_gated_http_client(
                timeout=self._timeout,
                transport=transport,
                max_response_bytes=MAX_JWKS_BYTES,
            )
            if self._jwks_url
            else None
        )
        self._lock = threading.Lock()
        self._cached_keys: dict[str, Any] = {}
        self._cache_expires_at: float = 0.0

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def __enter__(self) -> SupabaseJwtVerifier:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __call__(self, token: str) -> Session | None:
        return self.verify(token)

    def verify(self, token: str) -> Session | None:
        if not isinstance(token, str) or not token:
            return None
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return None

        alg = header.get("alg")
        if not isinstance(alg, str):
            return None

        if alg in _ASYMMETRIC_ALGORITHMS:
            key = self._resolve_asymmetric_key(header.get("kid"))
            if key is None:
                return None
            return self._decode_and_build_session(token, key, algorithms=[alg])

        if alg == _SYMMETRIC_ALGORITHM:
            if not self._jwt_secret:
                return None
            return self._decode_and_build_session(
                token,
                self._jwt_secret,
                algorithms=[_SYMMETRIC_ALGORITHM],
            )

        return None

    def _decode_and_build_session(
        self,
        token: str,
        key: Any,
        *,
        algorithms: list[str],
    ) -> Session | None:
        decode_kwargs: dict[str, Any] = {
            "algorithms": algorithms,
            "audience": self._audience,
            "options": {
                "require": ["exp", "sub", "aud", "iss"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_aud": True,
                "verify_iss": self._issuer is not None,
            },
        }
        if self._issuer is not None:
            decode_kwargs["issuer"] = self._issuer

        try:
            claims = jwt.decode(token, key, **decode_kwargs)
        except jwt.PyJWTError:
            return None

        sub = claims.get("sub")
        iss = claims.get("iss")
        if not isinstance(sub, str) or not sub.strip() or any(c.isspace() for c in sub):
            return None
        if not isinstance(iss, str) or not iss.strip():
            return None

        return Session(access_token=token, account_uuid=sub)

    def _resolve_asymmetric_key(self, kid: object) -> Any | None:
        if not self._jwks_url or self._client is None:
            return None
        if not isinstance(kid, str) or not kid:
            return None

        now = self._clock()
        with self._lock:
            if now < self._cache_expires_at and kid in self._cached_keys:
                return self._cached_keys[kid]

        keys = self._refresh_jwks()
        if keys is None:
            return None
        return keys.get(kid)

    def _refresh_jwks(self) -> dict[str, Any] | None:
        assert self._jwks_url is not None
        assert self._client is not None
        try:
            response = self._client.get(self._jwks_url)
            if not 200 <= response.status_code < 300:
                logger.warning("Supabase JWKS refresh returned HTTP %s", response.status_code)
                return None
            payload = response.json()
            if not isinstance(payload, dict):
                logger.warning("Supabase JWKS refresh returned non-object JSON payload")
                return None
            jwk_set = PyJWKSet.from_dict(payload)
        except Exception as error:
            logger.warning("Supabase JWKS refresh failed: %s", type(error).__name__)
            return None

        parsed: dict[str, Any] = {}
        for jwk_key in jwk_set.keys:
            if jwk_key.key_id:
                parsed[jwk_key.key_id] = jwk_key.key

        with self._lock:
            self._cached_keys = parsed
            self._cache_expires_at = self._clock() + self._cache_ttl
        return parsed


def extract_bearer_token(authorization: str | None) -> str:
    if authorization is None:
        raise MissingBearerToken

    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise InvalidBearerToken

    return parts[1]


def authenticate_bearer_token(
    authorization: str | None,
    verifier: SessionVerifier | None = None,
) -> Session:
    token = extract_bearer_token(authorization)
    if verifier is None:
        raise SessionAuthenticationNotConfigured

    session = verifier(token)
    if session is None:
        raise InvalidBearerToken
    return session


def _resolve_app_verifier() -> SessionVerifier | None:
    configured = current_app.config.get("SESSION_VERIFIER")
    if configured is not None:
        return configured

    settings = current_app.config.get("SETTINGS")
    if not isinstance(settings, Settings):
        return None
    try:
        settings.require_jwt_verification()
    except ValueError:
        return None

    verifier = SupabaseJwtVerifier(settings=settings)
    current_app.config["SESSION_VERIFIER"] = verifier
    return verifier


def _resolve_app_database() -> Any:
    configured = current_app.config.get("DATABASE")
    if configured is not None:
        return configured

    settings = current_app.config.get("SETTINGS")
    db = SupabaseDatabase(settings=settings if isinstance(settings, Settings) else None)
    current_app.config["DATABASE"] = db
    return db


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _authenticate_current_request() -> AuthenticatedUser:
    cached = getattr(g, "authenticated_user", None)
    if isinstance(cached, AuthenticatedUser):
        return cached

    verifier = _resolve_app_verifier()
    session = authenticate_bearer_token(
        request.headers.get("Authorization"),
        verifier=verifier,
    )

    db = _resolve_app_database()
    profile = db.get_by_uuid("profile", session.account_uuid)
    if not isinstance(profile, dict):
        raise InvalidBearerToken
    if profile.get("archivedAt") is not None:
        raise InvalidBearerToken

    role = profile.get("role")
    display_name = profile.get("displayName")
    if not isinstance(role, str) or role not in CANONICAL_ROLES:
        raise InvalidBearerToken
    if not isinstance(display_name, str) or not display_name:
        raise InvalidBearerToken

    user = AuthenticatedUser(
        account_uuid=session.account_uuid,
        role=role,
        display_name=display_name,
        public_attribution_enabled=bool(profile.get("publicAttributionEnabled", True)),
        consent_notice_uuid=_optional_str(profile.get("consentNoticeUuid")),
        consent_given_at=_optional_str(profile.get("consentGivenAt")),
        license_accepted_at=_optional_str(profile.get("licenseAcceptedAt")),
        access_token=session.access_token,
    )
    g.authenticated_user = user
    return user


def current_user() -> AuthenticatedUser:
    user = getattr(g, "authenticated_user", None)
    if not isinstance(user, AuthenticatedUser):
        raise RuntimeError("current_user() requires an authenticated request context")
    return user


def require_auth(func: Callable[_P, _R]) -> Callable[_P, _R]:
    @wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        _authenticate_current_request()
        return func(*args, **kwargs)

    return wrapper


def require_role(*roles: str) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    if not roles:
        raise ValueError("require_role requires at least one canonical role")
    invalid = [role for role in roles if role not in CANONICAL_ROLES]
    if invalid:
        raise ValueError(f"unsupported role(s): {', '.join(invalid)}")
    allowed = frozenset(roles)

    def decorator(func: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(func)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            user = _authenticate_current_request()
            if user.role not in allowed:
                raise InsufficientRoleError
            return func(*args, **kwargs)

        return wrapper

    return decorator


def require_current_consent(func: Callable[_P, _R]) -> Callable[_P, _R]:
    @wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        user = _authenticate_current_request()
        db = _resolve_app_database()
        current_notice_uuid = db.current_privacy_notice_uuid()
        if not user.has_consent_for(current_notice_uuid):
            raise ConsentRequiredError
        return func(*args, **kwargs)

    return wrapper
