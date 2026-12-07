from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from functools import wraps
from typing import Any, ParamSpec, TypeVar

from flask import current_app, g, request

from sentinel_api.config import Settings
from sentinel_api.database import SupabaseDatabase
from sentinel_api.jwt_verifier import (
    DEFAULT_JWKS_CACHE_TTL_SECONDS,
    DEFAULT_JWKS_TIMEOUT_SECONDS,
    MAX_JWKS_BYTES,
    Session,
    SessionVerifier,
    SupabaseJwtVerifier,
)
from sentinel_api.translation import USER_ROLE_API_TO_DB

_P = ParamSpec("_P")
_R = TypeVar("_R")


class UserRole(str, Enum):
    CONTRIBUTOR = "contributor"
    REVIEWER = "reviewer"
    ADMINISTRATOR = "administrator"


CANONICAL_ROLES = frozenset(role.value for role in UserRole)
assert CANONICAL_ROLES == frozenset(USER_ROLE_API_TO_DB.keys())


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
class AuthenticatedUser:
    account_uuid: str
    role: UserRole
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


def _parse_user_role(value: object) -> UserRole | None:
    if isinstance(value, UserRole):
        return value
    if not isinstance(value, str):
        return None
    try:
        return UserRole(value)
    except ValueError:
        return None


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

    role = _parse_user_role(profile.get("role"))
    display_name = profile.get("displayName")
    if role is None:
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


def require_role(*roles: UserRole | str) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    if not roles:
        raise ValueError("require_role requires at least one canonical role")
    allowed: set[UserRole] = set()
    invalid: list[str] = []
    for role in roles:
        parsed = _parse_user_role(role)
        if parsed is None:
            invalid.append(str(role))
        else:
            allowed.add(parsed)
    if invalid:
        raise ValueError(f"unsupported role(s): {', '.join(invalid)}")
    allowed_roles = frozenset(allowed)

    def decorator(func: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(func)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            user = _authenticate_current_request()
            if user.role not in allowed_roles:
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


__all__ = [
    "AuthenticatedUser",
    "CANONICAL_ROLES",
    "ConsentRequiredError",
    "DEFAULT_JWKS_CACHE_TTL_SECONDS",
    "DEFAULT_JWKS_TIMEOUT_SECONDS",
    "InsufficientRoleError",
    "InvalidBearerToken",
    "MAX_JWKS_BYTES",
    "MissingBearerToken",
    "Session",
    "SessionAuthenticationNotConfigured",
    "SessionVerifier",
    "SupabaseJwtVerifier",
    "UserRole",
    "authenticate_bearer_token",
    "current_user",
    "extract_bearer_token",
    "require_auth",
    "require_current_consent",
    "require_role",
]
