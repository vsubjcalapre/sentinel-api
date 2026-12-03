from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


class MissingBearerToken(Exception):
    """Raised when a protected operation has no bearer token."""


class InvalidBearerToken(Exception):
    """Raised when a bearer token cannot be parsed or verified."""


class SessionAuthenticationNotConfigured(Exception):
    """Raised until the sign-in and token-verification flow is defined."""


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    account_uuid: str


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
