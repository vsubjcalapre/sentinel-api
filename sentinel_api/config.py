from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit


def _parse_origins(value: str) -> frozenset[str]:
    origins: set[str] = set()
    for candidate in value.split(","):
        origin = candidate.strip().rstrip("/")
        if not origin:
            continue
        parsed = urlsplit(origin)
        if (
            origin == "*"
            or parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("CORS_ALLOWED_ORIGINS must contain only explicit origins")
        origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
    return frozenset(origins)


def _optional_environment_value(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    cors_allowed_origins: frozenset[str]
    supabase_url: str | None = None
    supabase_anon_key: str | None = None

    @classmethod
    def from_environment(cls) -> Settings:
        supabase_url = _optional_environment_value("SUPABASE_URL")
        if supabase_url is not None:
            parsed_url = urlsplit(supabase_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise ValueError("SUPABASE_URL must be an HTTP(S) URL")
            supabase_url = supabase_url.rstrip("/")

        return cls(
            cors_allowed_origins=_parse_origins(
                os.environ.get("CORS_ALLOWED_ORIGINS", "")
            ),
            supabase_url=supabase_url,
            supabase_anon_key=_optional_environment_value("SUPABASE_ANON_KEY"),
        )

    def require_supabase_configuration(self) -> tuple[str, str]:
        if self.supabase_url is None or self.supabase_anon_key is None:
            raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")
        return self.supabase_url, self.supabase_anon_key
