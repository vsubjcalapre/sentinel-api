from __future__ import annotations

from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Callable

import httpx
from flask import current_app, g, request
from supabase_auth.errors import AuthApiError

from sentinel_api.database import DatabaseError
from sentinel_api.supabase_client import get_supabase


class MissingBearerToken(Exception):
    """Raised when a protected operation has no bearer token."""


class InvalidBearerToken(Exception):
    """Raised when a bearer token cannot be parsed or verified."""


class SessionAuthenticationNotConfigured(Exception):
    """Raised until the sign-in and token-verification flow is defined."""


class SessionVerificationUnavailable(Exception):
    """Raised when Supabase Auth cannot verify the supplied token."""


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    account_uuid: str
    role: str = "contributor"
    display_name: str = ""
    consent_current: bool = False


SessionVerifier = Callable[[str], Session | None]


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


def verify_supabase_access_token(token: str) -> Session | None:
    try:
        client = get_supabase(require_server_key=True)
    except ValueError as error:
        raise SessionAuthenticationNotConfigured from error
    try:
        user_response = client.auth.get_user(token)
    except AuthApiError as error:
        if error.status in {400, 401, 403}:
            return None
        raise SessionVerificationUnavailable from error
    except httpx.HTTPError as error:
        raise SessionVerificationUnavailable from error

    user = getattr(user_response, "user", None)
    account_uuid = getattr(user, "id", None)
    if not isinstance(account_uuid, str) or not account_uuid:
        return None

    try:
        context = client.rpc(
            "get_request_context",
            {"p_account": account_uuid},
        ).execute().data
    except Exception as error:
        raise DatabaseError("Supabase request context is unavailable") from error

    if isinstance(context, list):
        context = context[0] if context else None
    if not isinstance(context, dict):
        return None
    role = context.get("role")
    display_name = context.get("display_name")
    return Session(
        access_token=token,
        account_uuid=account_uuid,
        role=role if isinstance(role, str) else "",
        display_name=display_name if isinstance(display_name, str) else "",
        consent_current=context.get("consent_current") is True,
    )


def request_session() -> Session:
    cached = getattr(g, "sentinel_session", None)
    if isinstance(cached, Session):
        return cached
    verifier = current_app.config.get(
        "SESSION_VERIFIER",
        verify_supabase_access_token,
    )
    session = authenticate_bearer_token(
        request.headers.get("Authorization"),
        verifier,
    )
    g.sentinel_session = session
    return session


def require_roles(
    *roles: str,
    consent_required: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorate(
        handler: Callable[..., Any],
    ) -> Callable[..., Any]:
        @wraps(handler)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            session = request_session()
            if session.role not in roles:
                from sentinel_api.errors import AccessDenied

                raise AccessDenied
            if (
                consent_required
                and not session.consent_current
            ):
                from sentinel_api.errors import ConsentRequired

                raise ConsentRequired
            return handler(*args, **kwargs)

        return guarded

    return decorate
