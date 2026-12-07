from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from jwt import PyJWKSet

from sentinel_api.config import Settings
from sentinel_api.supabase_client import (
    DEFAULT_DB_TIMEOUT_SECONDS,
    build_gated_http_client,
    validate_timeout,
)

logger = logging.getLogger(__name__)

DEFAULT_JWKS_TIMEOUT_SECONDS = DEFAULT_DB_TIMEOUT_SECONDS
DEFAULT_JWKS_CACHE_TTL_SECONDS = 300.0
DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS = 30.0
MAX_JWKS_BYTES = 262_144  # 256 KB cap on JWKS payloads
_ASYMMETRIC_ALGORITHMS = frozenset({"ES256", "RS256"})
_SYMMETRIC_ALGORITHM = "HS256"
_JWKS_WELL_KNOWN_SUFFIX = "/.well-known/jwks.json"


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    account_uuid: str


SessionVerifier = Callable[[str], Session | None]


def _derive_expected_issuer(
    supabase_url: str | None,
    jwks_url: str | None,
) -> str | None:
    if supabase_url:
        return f"{supabase_url.rstrip('/')}/auth/v1"
    if jwks_url and jwks_url.endswith(_JWKS_WELL_KNOWN_SUFFIX):
        prefix = jwks_url[: -len(_JWKS_WELL_KNOWN_SUFFIX)].rstrip("/")
        if prefix:
            return prefix
    return None


class SupabaseJwtVerifier:
    """Verifies Supabase JWTs locally via cached JWKS (ES256/RS256) or optional HS256 secret."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_JWKS_TIMEOUT_SECONDS,
        cache_ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS,
        min_refresh_interval_seconds: float = DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._timeout = validate_timeout(timeout)
        if cache_ttl_seconds <= 0:
            raise ValueError("cache_ttl_seconds must be positive")
        if min_refresh_interval_seconds < 0:
            raise ValueError("min_refresh_interval_seconds must be non-negative")
        self._cache_ttl = float(cache_ttl_seconds)
        self._min_refresh_interval = float(min_refresh_interval_seconds)
        self._clock = clock

        resolved_settings = settings or Settings.from_environment()
        jwt_config = resolved_settings.require_jwt_verification()
        self._jwks_url = jwt_config.jwks_url
        self._jwt_secret = jwt_config.jwt_secret
        self._audience = jwt_config.audience
        self._issuer = _derive_expected_issuer(
            resolved_settings.supabase_url,
            self._jwks_url,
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
        self._last_refresh_at: float | None = None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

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

        with self._lock:
            now = self._clock()
            cache_valid = now < self._cache_expires_at
            if cache_valid and kid in self._cached_keys:
                return self._cached_keys[kid]

            if (
                self._last_refresh_at is not None
                and now - self._last_refresh_at < self._min_refresh_interval
            ):
                return self._cached_keys.get(kid) if cache_valid else None

            keys = self._refresh_jwks_locked()
            if keys is None:
                return None
            return keys.get(kid)

    def _refresh_jwks_locked(self) -> dict[str, Any] | None:
        assert self._jwks_url is not None
        assert self._client is not None
        self._last_refresh_at = self._clock()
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

        self._cached_keys = parsed
        self._cache_expires_at = self._clock() + self._cache_ttl
        return parsed
