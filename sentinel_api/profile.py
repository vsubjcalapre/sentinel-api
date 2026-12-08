"""Privacy Notice, Contributor Consent, and profile management (issue #6).

Consent is recorded in one ``UPDATE`` of the caller's ``profile`` row that sets
the accepted notice, the consent time, and the license acceptance time
together, matching ``profile_consent_complete_chk``. Both timestamps are set by
the server; clients never send them.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sentinel_api.audit import AuditAction, AuditEntityType, record_audit_event
from sentinel_api.auth import AuthenticatedUser, InvalidBearerToken
from sentinel_api.database import QueryFilter
from sentinel_api.errors import ValidationError

DISPLAY_NAME_MAX_LENGTH = 40

PRIVACY_NOTICE_COLUMNS: tuple[str, ...] = ("uuid", "version", "url", "effectiveAt")

# Line and paragraph separators break a name across lines just like control
# characters do, so they are refused as well.
_REFUSED_CHARACTER_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})

_PROFILE_UPDATE_FIELDS = frozenset({"displayName", "attributionPreference"})
_CONSENT_FIELDS = frozenset(
    {
        "privacyNoticeUuid",
        "acceptPrivacyNotice",
        "acceptLicense",
        "displayName",
        "attributionPreference",
    }
)


class AttributionPreference(str, Enum):
    DISPLAY_NAME = "display_name"
    ANONYMOUS = "anonymous"


class PrivacyNoticeUnavailableError(Exception):
    """Raised when no Privacy Notice is in effect, so Consent cannot be given."""


class ConsentNoticeOutdatedError(Exception):
    """Raised when Consent names a Privacy Notice that is no longer current."""


@dataclass(frozen=True)
class ConsentRequest:
    privacy_notice_uuid: str
    display_name: str
    public_attribution_enabled: bool


def attribution_preference_for(public_attribution_enabled: bool) -> str:
    if public_attribution_enabled:
        return AttributionPreference.DISPLAY_NAME.value
    return AttributionPreference.ANONYMOUS.value


def parse_display_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValidationError("displayName must be a string")
    name = value.strip()
    if not 1 <= len(name) <= DISPLAY_NAME_MAX_LENGTH:
        raise ValidationError("displayName must be 1 to 40 characters")
    if any(
        unicodedata.category(character) in _REFUSED_CHARACTER_CATEGORIES
        for character in name
    ):
        raise ValidationError("displayName must not contain control characters")
    return name


def parse_attribution_preference(value: object) -> bool:
    """Return ``public_attribution_enabled`` for an API attribution preference."""
    if not isinstance(value, str):
        raise ValidationError("attributionPreference must be a string")
    try:
        preference = AttributionPreference(value)
    except ValueError as error:
        raise ValidationError("attributionPreference is invalid") from error
    return preference is AttributionPreference.DISPLAY_NAME


def _parse_uuid(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a UUID")
    try:
        return str(UUID(value))
    except ValueError as error:
        raise ValidationError(f"{name} must be a UUID") from error


def _require_object(body: object, allowed: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(body, dict):
        raise ValidationError("request body must be a JSON object")
    if not set(body).issubset(allowed):
        raise ValidationError("request body contains unknown fields")
    return body


def parse_profile_update(body: object) -> dict[str, object]:
    """Validate a ``PATCH /v1/me`` body into ``profile`` column values."""
    fields = _require_object(body, _PROFILE_UPDATE_FIELDS)
    if not fields:
        raise ValidationError("request body must change at least one field")
    values: dict[str, object] = {}
    if "displayName" in fields:
        values["displayName"] = parse_display_name(fields["displayName"])
    if "attributionPreference" in fields:
        values["publicAttributionEnabled"] = parse_attribution_preference(
            fields["attributionPreference"]
        )
    return values


def parse_consent_request(body: object) -> ConsentRequest:
    """Validate a ``POST /v1/me/consent`` body. Every field is required."""
    fields = _require_object(body, _CONSENT_FIELDS)
    if set(fields) != _CONSENT_FIELDS:
        raise ValidationError("request body is missing required fields")
    if fields["acceptPrivacyNotice"] is not True or fields["acceptLicense"] is not True:
        raise ValidationError("the Privacy Notice and the license must both be accepted")
    return ConsentRequest(
        privacy_notice_uuid=_parse_uuid(fields["privacyNoticeUuid"], "privacyNoticeUuid"),
        display_name=parse_display_name(fields["displayName"]),
        public_attribution_enabled=parse_attribution_preference(
            fields["attributionPreference"]
        ),
    )


def resolve_notice_url(url: str, public_web_base_url: str | None) -> str:
    """Make a stored relative notice URL absolute when a web base URL is set."""
    if not public_web_base_url:
        return url
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc:
        return url
    base = public_web_base_url.rstrip("/")
    return f"{base}{url}" if url.startswith("/") else f"{base}/{url}"


def get_current_privacy_notice(
    db: Any,
    *,
    public_web_base_url: str | None = None,
) -> dict[str, object]:
    notice_uuid = db.current_privacy_notice_uuid()
    if notice_uuid is None:
        raise PrivacyNoticeUnavailableError
    notice = db.get_by_uuid("privacy_notice", notice_uuid, columns=PRIVACY_NOTICE_COLUMNS)
    if notice is None or not isinstance(notice.get("url"), str):
        raise PrivacyNoticeUnavailableError
    return {
        "uuid": notice.get("uuid"),
        "version": notice.get("version"),
        "url": resolve_notice_url(notice["url"], public_web_base_url),
        "effectiveAt": notice.get("effectiveAt"),
    }


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def build_user_profile(
    db: Any,
    *,
    display_name: str,
    role: str,
    public_attribution_enabled: bool,
    consent_notice_uuid: str | None,
    consent_given_at: str | None,
    license_accepted_at: str | None,
) -> dict[str, object]:
    """Return the ``UserProfile`` view, including the accepted notice version."""
    consent_policy_version: str | None = None
    if consent_notice_uuid is not None:
        accepted = db.get_by_uuid(
            "privacy_notice",
            consent_notice_uuid,
            columns=("version",),
        )
        if accepted is not None:
            consent_policy_version = _optional_str(accepted.get("version"))

    current_notice_uuid = db.current_privacy_notice_uuid()
    consent_current = (
        current_notice_uuid is not None
        and consent_notice_uuid == current_notice_uuid
        and consent_given_at is not None
        and license_accepted_at is not None
    )
    return {
        "displayName": display_name,
        "role": role,
        "attributionPreference": attribution_preference_for(public_attribution_enabled),
        "consentPolicyVersion": consent_policy_version,
        "consentRecordedAt": consent_given_at,
        "consentCurrent": consent_current,
    }


def user_profile_for(db: Any, user: AuthenticatedUser) -> dict[str, object]:
    return build_user_profile(
        db,
        display_name=user.display_name,
        role=user.role.value,
        public_attribution_enabled=user.public_attribution_enabled,
        consent_notice_uuid=user.consent_notice_uuid,
        consent_given_at=user.consent_given_at,
        license_accepted_at=user.license_accepted_at,
    )


def _user_profile_for_row(db: Any, row: Mapping[str, object]) -> dict[str, object]:
    display_name = row.get("displayName")
    role = row.get("role")
    return build_user_profile(
        db,
        display_name=display_name if isinstance(display_name, str) else "",
        role=role if isinstance(role, str) else "",
        public_attribution_enabled=bool(row.get("publicAttributionEnabled", True)),
        consent_notice_uuid=_optional_str(row.get("consentNoticeUuid")),
        consent_given_at=_optional_str(row.get("consentGivenAt")),
        license_accepted_at=_optional_str(row.get("licenseAcceptedAt")),
    )


def _update_own_profile(
    db: Any,
    user: AuthenticatedUser,
    values: Mapping[str, object],
) -> dict[str, object]:
    rows = db.update(
        "profile",
        values,
        filters=[
            QueryFilter(column="uuid", operator="eq", value=user.account_uuid),
            QueryFilter(column="archivedAt", operator="is", value=None),
        ],
    )
    if len(rows) != 1:
        # The profile was archived or erased after authentication.
        raise InvalidBearerToken
    return rows[0]


def update_profile(
    db: Any,
    user: AuthenticatedUser,
    values: Mapping[str, object],
) -> dict[str, object]:
    row = _update_own_profile(db, user, values)
    record_audit_event(
        db,
        actor=user.account_uuid,
        action=AuditAction.PROFILE_UPDATED,
        entity_type=AuditEntityType.PROFILE,
        entity_uuid=user.account_uuid,
    )
    return _user_profile_for_row(db, row)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_consent(
    db: Any,
    user: AuthenticatedUser,
    consent: ConsentRequest,
    *,
    now_fn: Callable[[], str] = _utc_now_iso,
) -> dict[str, object]:
    current_notice_uuid = db.current_privacy_notice_uuid()
    if current_notice_uuid is None:
        raise PrivacyNoticeUnavailableError
    if str(UUID(current_notice_uuid)) != consent.privacy_notice_uuid:
        raise ConsentNoticeOutdatedError

    recorded_at = now_fn()
    # One UPDATE: the notice, consent time, and license time change together.
    row = _update_own_profile(
        db,
        user,
        {
            "displayName": consent.display_name,
            "publicAttributionEnabled": consent.public_attribution_enabled,
            "consentNoticeUuid": current_notice_uuid,
            "consentGivenAt": recorded_at,
            "licenseAcceptedAt": recorded_at,
        },
    )
    record_audit_event(
        db,
        actor=user.account_uuid,
        action=AuditAction.CONSENT_RECORDED,
        entity_type=AuditEntityType.PROFILE,
        entity_uuid=user.account_uuid,
    )
    return _user_profile_for_row(db, row)


__all__ = [
    "DISPLAY_NAME_MAX_LENGTH",
    "AttributionPreference",
    "ConsentNoticeOutdatedError",
    "ConsentRequest",
    "PrivacyNoticeUnavailableError",
    "attribution_preference_for",
    "build_user_profile",
    "get_current_privacy_notice",
    "parse_attribution_preference",
    "parse_consent_request",
    "parse_display_name",
    "parse_profile_update",
    "record_consent",
    "resolve_notice_url",
    "update_profile",
    "user_profile_for",
]
