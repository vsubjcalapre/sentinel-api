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


@dataclass(frozen=True)
class Settings:
    cors_allowed_origins: frozenset[str]

    @classmethod
    def from_environment(cls) -> Settings:
        return cls(
            cors_allowed_origins=_parse_origins(
                os.environ.get("CORS_ALLOWED_ORIGINS", "")
            )
        )
