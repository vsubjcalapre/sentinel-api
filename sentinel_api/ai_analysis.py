from __future__ import annotations

import base64
import json
import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Protocol
from uuid import UUID

import httpx

from sentinel_api.audit import AuditAction, AuditEntityType, record_audit_event
from sentinel_api.config import Settings
from sentinel_api.database import QueryFilter
from sentinel_api.storage import StorageError
from sentinel_api.supabase_client import validate_timeout

AI_PROVIDER_GEMINI = "gemini"
AI_MODEL_DEFAULT = "gemini-2.5-flash"
AI_ANALYSIS_TYPE_SPECIES = "species_suggestion"
AI_DISCLAIMER = "AI-assisted suggestion — not verified"

DEFAULT_GEMINI_TIMEOUT_SECONDS = 4.5
MAX_GEMINI_RESPONSE_BYTES = 262_144
MAX_SUGGESTIONS = 3

OBSERVATION_RETRY_COOLDOWN_SECONDS = 60
CONTRIBUTOR_HOURLY_RETRY_LIMIT = 5
CONTRIBUTOR_RETRY_WINDOW_SECONDS = 3600
GLOBAL_RPM_LIMIT = 10
GLOBAL_RPM_WINDOW_SECONDS = 60

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"

class AiStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class AiErrorCode(str, Enum):
    GEMINI_TIMEOUT = "gemini_timeout"
    GEMINI_HTTP_ERROR = "gemini_http_error"
    GEMINI_INVALID_RESPONSE = "gemini_invalid_response"
    GEMINI_NOT_CONFIGURED = "gemini_not_configured"
    GEMINI_RATE_LIMITED = "gemini_rate_limited"
    GEMINI_INSUFFICIENT_INPUT = "gemini_insufficient_input"

_RETRYABLE_OBSERVATION_STATUSES: frozenset[str] = frozenset(
    {"pending", "claimed", "needs_changes"}
)

_OBSERVATION_AI_COLUMNS: tuple[str, ...] = (
    "uuid",
    "createdBy",
    "status",
    "archivedAt",
    "wildlifeCategory",
    "claimedCommonName",
    "claimedScientificName",
    "description",
    "habitatNotes",
    "behaviorNotes",
)


class AiRetryNotFoundError(Exception):
    """Raised when the target Observation is missing, archived, or not owned by caller."""


class AiRetryInvalidStatusError(Exception):
    """Raised when the Observation is in a terminal status and cannot retry AI Analysis."""


class AiRetryConflictError(Exception):
    """Raised when no failed AI Analysis exists for the Observation."""


class AiRetryRateLimitedError(Exception):
    """Raised when a Contributor retry exceeds cooldown, hourly quota, or global RPM limits."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("AI Analysis retry rate limit exceeded")
        self.retry_after_seconds = max(1, int(retry_after_seconds))

_LOGGER = logging.getLogger(__name__)

_SYSTEM_INSTRUCTION = (
    "You are a wildlife species identification assistant for BioMap Leyte in the Philippines. "
    "Given an Observation's wildlife category, optional Contributor notes, and optional photo, "
    "return up to 3 ranked candidate species suggestions in JSON matching the requested schema. "
    "Suggestions are unverified hypotheses, never authoritative confirmations. "
    "If the input is too ambiguous or cannot be identified, return an empty suggestions array."
)

_RESPONSE_SCHEMA: dict[str, object] = {
    "type": "OBJECT",
    "required": ["suggestions"],
    "properties": {
        "suggestions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "required": ["commonName", "scientificName", "confidence", "rationale"],
                "properties": {
                    "commonName": {"type": "STRING"},
                    "scientificName": {"type": "STRING", "nullable": True},
                    "confidence": {"type": "NUMBER"},
                    "rationale": {"type": "STRING"},
                },
            },
        }
    },
}


@dataclass(frozen=True)
class SpeciesSuggestion:
    common_name: str
    scientific_name: str | None
    confidence: float
    rationale: str

    def to_api_dict(self) -> dict[str, object]:
        return {
            "commonName": self.common_name,
            "scientificName": self.scientific_name,
            "confidence": self.confidence,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class SpeciesSuggestionInput:
    wildlife_category: str | None = None
    claimed_common_name: str | None = None
    claimed_scientific_name: str | None = None
    description: str | None = None
    habitat_notes: str | None = None
    behavior_notes: str | None = None
    photo_bytes: bytes | None = None
    photo_mime_type: str | None = None

    def has_descriptive_text(self) -> bool:
        return any(
            isinstance(value, str) and bool(value.strip())
            for value in (
                self.claimed_common_name,
                self.claimed_scientific_name,
                self.description,
                self.habitat_notes,
                self.behavior_notes,
            )
        )

    def has_photo(self) -> bool:
        return bool(self.photo_bytes) and isinstance(self.photo_mime_type, str) and bool(
            self.photo_mime_type.strip()
        )


@dataclass(frozen=True)
class SpeciesSuggestionResult:
    status: AiStatus
    provider: str = AI_PROVIDER_GEMINI
    model: str = AI_MODEL_DEFAULT
    suggestions: tuple[SpeciesSuggestion, ...] = ()
    error_code: AiErrorCode | None = None


class SpeciesSuggestionProvider(Protocol):
    provider_name: str
    model_name: str

    def suggest(self, request: SpeciesSuggestionInput) -> SpeciesSuggestionResult: ...


class GeminiSpeciesSuggestionProvider:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_GEMINI_TIMEOUT_SECONDS,
        model: str = AI_MODEL_DEFAULT,
    ) -> None:
        self._timeout = validate_timeout(timeout)
        resolved_settings = settings or Settings.from_environment()
        gemini_config = resolved_settings.require_gemini()
        self._api_key = gemini_config.api_key
        self._transport = transport
        self.provider_name = AI_PROVIDER_GEMINI
        self.model_name = model

    def suggest(self, request: SpeciesSuggestionInput) -> SpeciesSuggestionResult:
        payload = self._build_request_payload(request)
        endpoint = f"{GEMINI_BASE_URL}/v1beta/models/{self.model_name}:generateContent"

        try:
            with httpx.Client(
                timeout=self._timeout,
                transport=self._transport,
                http2=False,
            ) as client:
                with client.stream(
                    "POST",
                    endpoint,
                    headers={
                        "x-goog-api-key": self._api_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                ) as response:
                    if not 200 <= response.status_code < 300:
                        _LOGGER.warning(
                            "Gemini AI Analysis returned HTTP status %d",
                            response.status_code,
                        )
                        return self._failed(AiErrorCode.GEMINI_HTTP_ERROR)

                    chunks: list[bytes] = []
                    total_bytes = 0
                    for chunk in response.iter_bytes():
                        total_bytes += len(chunk)
                        if total_bytes > MAX_GEMINI_RESPONSE_BYTES:
                            _LOGGER.warning("Gemini AI Analysis response exceeded size cap")
                            return self._failed(AiErrorCode.GEMINI_INVALID_RESPONSE)
                        chunks.append(chunk)
                    raw_body = b"".join(chunks)
        except httpx.TimeoutException:
            _LOGGER.warning("Gemini AI Analysis request timed out")
            return self._failed(AiErrorCode.GEMINI_TIMEOUT)
        except httpx.HTTPError:
            _LOGGER.warning("Gemini AI Analysis HTTP transport failed")
            return self._failed(AiErrorCode.GEMINI_HTTP_ERROR)

        suggestions = self._parse_response(raw_body)
        if suggestions is None:
            return self._failed(AiErrorCode.GEMINI_INVALID_RESPONSE)

        return SpeciesSuggestionResult(
            status=AiStatus.COMPLETED,
            provider=self.provider_name,
            model=self.model_name,
            suggestions=suggestions,
            error_code=None,
        )

    def _failed(self, error_code: AiErrorCode) -> SpeciesSuggestionResult:
        return SpeciesSuggestionResult(
            status=AiStatus.FAILED,
            provider=self.provider_name,
            model=self.model_name,
            suggestions=(),
            error_code=error_code,
        )

    @staticmethod
    def _build_request_payload(request: SpeciesSuggestionInput) -> dict[str, object]:
        lines: list[str] = ["Observation details:"]
        field_pairs = (
            ("Wildlife category", request.wildlife_category),
            ("Claimed common name", request.claimed_common_name),
            ("Claimed scientific name", request.claimed_scientific_name),
            ("Description", request.description),
            ("Habitat notes", request.habitat_notes),
            ("Behavior notes", request.behavior_notes),
        )
        for label, value in field_pairs:
            if isinstance(value, str) and value.strip():
                lines.append(f"- {label}: {value.strip()}")

        parts: list[dict[str, object]] = [{"text": "\n".join(lines)}]
        if request.has_photo():
            assert request.photo_bytes is not None
            assert request.photo_mime_type is not None
            parts.append(
                {
                    "inlineData": {
                        "mimeType": request.photo_mime_type.strip(),
                        "data": base64.b64encode(request.photo_bytes).decode("ascii"),
                    }
                }
            )

        return {
            "systemInstruction": {"parts": [{"text": _SYSTEM_INSTRUCTION}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }

    @staticmethod
    def _parse_response(raw_body: bytes) -> tuple[SpeciesSuggestion, ...] | None:
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(body, dict):
            return None

        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return None
        first_candidate = candidates[0]
        if not isinstance(first_candidate, dict):
            return None
        content = first_candidate.get("content")
        if not isinstance(content, dict):
            return None
        parts = content.get("parts")
        if not isinstance(parts, list) or not parts:
            return None
        first_part = parts[0]
        if not isinstance(first_part, dict):
            return None
        raw_text = first_part.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            return None

        try:
            parsed = json.loads(raw_text)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None

        raw_suggestions = parsed.get("suggestions")
        if not isinstance(raw_suggestions, list):
            return None

        validated: list[SpeciesSuggestion] = []
        for item in raw_suggestions[:MAX_SUGGESTIONS]:
            suggestion = _validate_suggestion(item)
            if suggestion is None:
                return None
            validated.append(suggestion)
        return tuple(validated)


def _validate_suggestion(item: object) -> SpeciesSuggestion | None:
    if not isinstance(item, Mapping):
        return None
    common_name = item.get("commonName")
    if not isinstance(common_name, str) or not common_name.strip():
        return None

    scientific_name_raw = item.get("scientificName")
    if scientific_name_raw is None:
        scientific_name: str | None = None
    elif isinstance(scientific_name_raw, str):
        cleaned_sci = scientific_name_raw.strip()
        scientific_name = cleaned_sci if cleaned_sci else None
    else:
        return None

    confidence = item.get("confidence")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not 0.0 <= float(confidence) <= 1.0
    ):
        return None

    rationale = item.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        return None

    return SpeciesSuggestion(
        common_name=common_name.strip(),
        scientific_name=scientific_name,
        confidence=float(confidence),
        rationale=rationale.strip(),
    )


def project_ai_analysis(row: Mapping[str, object]) -> dict[str, object]:
    """Build the client-facing AI Analysis projection with server-enforced disclaimer."""
    status = str(row.get("status") or AiStatus.FAILED.value)
    suggestions: list[dict[str, object]] = []
    if status == AiStatus.COMPLETED.value:
        structured = row.get("structuredResult")
        if isinstance(structured, Mapping):
            raw_suggestions = structured.get("suggestions")
            if isinstance(raw_suggestions, list):
                for item in raw_suggestions[:MAX_SUGGESTIONS]:
                    validated = _validate_suggestion(item)
                    if validated is not None:
                        suggestions.append(validated.to_api_dict())

    return {
        "id": row.get("uuid"),
        "observationId": row.get("observationUuid"),
        "analysisType": row.get("analysisType") or AI_ANALYSIS_TYPE_SPECIES,
        "status": status,
        "provider": row.get("provider") or AI_PROVIDER_GEMINI,
        "model": row.get("model") or AI_MODEL_DEFAULT,
        "disclaimer": AI_DISCLAIMER,
        "suggestions": suggestions,
        "updatedAt": row.get("updatedAt"),
    }


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int | None = None


class AiRateLimiter(Protocol):
    def check_retry(
        self,
        db: Any,
        *,
        account_uuid: str,
        existing_analysis: Mapping[str, object] | None,
        now: datetime | None = None,
    ) -> RateLimitDecision: ...

    def check_submission(
        self,
        db: Any,
        *,
        now: datetime | None = None,
    ) -> RateLimitDecision: ...


class DatabaseAiRateLimiter:
    def __init__(
        self,
        *,
        observation_cooldown_seconds: int = OBSERVATION_RETRY_COOLDOWN_SECONDS,
        contributor_hourly_limit: int = CONTRIBUTOR_HOURLY_RETRY_LIMIT,
        contributor_window_seconds: int = CONTRIBUTOR_RETRY_WINDOW_SECONDS,
        global_rpm_limit: int = GLOBAL_RPM_LIMIT,
        global_rpm_window_seconds: int = GLOBAL_RPM_WINDOW_SECONDS,
    ) -> None:
        self._observation_cooldown_seconds = observation_cooldown_seconds
        self._contributor_hourly_limit = contributor_hourly_limit
        self._contributor_window_seconds = contributor_window_seconds
        self._global_rpm_limit = global_rpm_limit
        self._global_rpm_window_seconds = global_rpm_window_seconds

    def check_retry(
        self,
        db: Any,
        *,
        account_uuid: str,
        existing_analysis: Mapping[str, object] | None,
        now: datetime | None = None,
    ) -> RateLimitDecision:
        current = _utc_now(now)

        # 1. Per-Observation retry cooldown
        if existing_analysis is not None:
            started_at = _parse_utc_timestamp(existing_analysis.get("startedAt"))
            if started_at is not None:
                elapsed = (current - started_at).total_seconds()
                if elapsed < self._observation_cooldown_seconds:
                    remaining = max(1, math.ceil(self._observation_cooldown_seconds - elapsed))
                    return RateLimitDecision(allowed=False, retry_after_seconds=remaining)

        # 2. Per-Contributor hourly retry quota
        contributor_cutoff = (
            current - timedelta(seconds=self._contributor_window_seconds)
        ).isoformat()
        recent_retries = db.list_page(
            "audit_log",
            filters=[
                QueryFilter(column="action", operator="eq", value=AuditAction.AI_ANALYSIS_RETRIED.value),
                QueryFilter(column="createdBy", operator="eq", value=account_uuid),
                QueryFilter(column="createdAt", operator="gte", value=contributor_cutoff),
            ],
            columns=("uuid", "createdAt"),
            order_by="createdAt",
            descending=False,
            offset=0,
            limit=self._contributor_hourly_limit,
        )
        if len(recent_retries) >= self._contributor_hourly_limit:
            oldest = _parse_utc_timestamp(recent_retries[0].get("createdAt"))
            remaining = _window_retry_after(oldest, current, self._contributor_window_seconds)
            return RateLimitDecision(allowed=False, retry_after_seconds=remaining)

        # 3. Global Gemini RPM cap
        return self.check_submission(db, now=current)

    def check_submission(
        self,
        db: Any,
        *,
        now: datetime | None = None,
    ) -> RateLimitDecision:
        current = _utc_now(now)
        rpm_cutoff = (current - timedelta(seconds=self._global_rpm_window_seconds)).isoformat()
        recent_runs = db.list_page(
            "ai_analysis",
            filters=[
                QueryFilter(column="startedAt", operator="gte", value=rpm_cutoff),
            ],
            columns=("uuid", "startedAt"),
            order_by="startedAt",
            descending=False,
            offset=0,
            limit=self._global_rpm_limit,
        )
        if len(recent_runs) >= self._global_rpm_limit:
            oldest = _parse_utc_timestamp(recent_runs[0].get("startedAt"))
            remaining = _window_retry_after(oldest, current, self._global_rpm_window_seconds)
            return RateLimitDecision(allowed=False, retry_after_seconds=remaining)
        return RateLimitDecision(allowed=True)


def _sanitize_error_code(error_code: AiErrorCode | str | None) -> AiErrorCode:
    if isinstance(error_code, AiErrorCode):
        return error_code
    if isinstance(error_code, str):
        try:
            return AiErrorCode(error_code)
        except ValueError:
            return AiErrorCode.GEMINI_INVALID_RESPONSE
    return AiErrorCode.GEMINI_INVALID_RESPONSE


def run_species_suggestion(
    db: Any,
    storage: Any | None,
    observation: Mapping[str, object],
    *,
    provider: SpeciesSuggestionProvider | None = None,
    rate_limiter: AiRateLimiter | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """Run synchronous species suggestion for an Observation without blocking callers."""
    observation_uuid = str(observation["uuid"])
    now = _utc_now(now_fn() if now_fn is not None else None)
    provider_name = getattr(provider, "provider_name", AI_PROVIDER_GEMINI)
    model_name = getattr(provider, "model_name", AI_MODEL_DEFAULT)

    if rate_limiter is not None:
        try:
            decision = rate_limiter.check_submission(db, now=now)
        except Exception:
            _LOGGER.warning("AI Analysis rate-limit check failed; recording unavailable")
            decision = RateLimitDecision(allowed=False, retry_after_seconds=1)
        if not decision.allowed:
            return _persist_ai_result(
                db,
                observation_uuid=observation_uuid,
                result=SpeciesSuggestionResult(
                    status=AiStatus.FAILED,
                    provider=provider_name,
                    model=model_name,
                    error_code=AiErrorCode.GEMINI_RATE_LIMITED,
                ),
                started_at_iso=None,
            )

    if provider is None:
        return _persist_ai_result(
            db,
            observation_uuid=observation_uuid,
            result=SpeciesSuggestionResult(
                status=AiStatus.FAILED,
                provider=provider_name,
                model=model_name,
                error_code=AiErrorCode.GEMINI_NOT_CONFIGURED,
            ),
            started_at_iso=None,
        )

    photo_bytes, photo_mime = _load_first_stripped_photo(db, storage, observation_uuid)
    suggestion_input = SpeciesSuggestionInput(
        wildlife_category=_optional_text(observation.get("wildlifeCategory")),
        claimed_common_name=_optional_text(observation.get("claimedCommonName")),
        claimed_scientific_name=_optional_text(observation.get("claimedScientificName")),
        description=_optional_text(observation.get("description")),
        habitat_notes=_optional_text(observation.get("habitatNotes")),
        behavior_notes=_optional_text(observation.get("behaviorNotes")),
        photo_bytes=photo_bytes,
        photo_mime_type=photo_mime,
    )

    if not suggestion_input.has_photo() and not suggestion_input.has_descriptive_text():
        return _persist_ai_result(
            db,
            observation_uuid=observation_uuid,
            result=SpeciesSuggestionResult(
                status=AiStatus.FAILED,
                provider=provider_name,
                model=model_name,
                error_code=AiErrorCode.GEMINI_INSUFFICIENT_INPUT,
            ),
            started_at_iso=None,
        )

    started_at_iso = _utc_now(now_fn() if now_fn is not None else None).isoformat()
    try:
        result = provider.suggest(suggestion_input)
    except Exception:
        _LOGGER.warning("AI Analysis provider raised an unexpected exception")
        result = SpeciesSuggestionResult(
            status=AiStatus.FAILED,
            provider=provider_name,
            model=model_name,
            suggestions=(),
            error_code=AiErrorCode.GEMINI_HTTP_ERROR,
        )

    return _persist_ai_result(
        db,
        observation_uuid=observation_uuid,
        result=result,
        started_at_iso=started_at_iso,
    )


def _persist_ai_result(
    db: Any,
    *,
    observation_uuid: str,
    result: SpeciesSuggestionResult,
    started_at_iso: str | None,
) -> dict[str, object]:
    if result.status == AiStatus.COMPLETED:
        status_value = AiStatus.COMPLETED.value
        structured_result: dict[str, object] | None = {
            "disclaimer": AI_DISCLAIMER,
            "suggestions": [
                item.to_api_dict() for item in result.suggestions[:MAX_SUGGESTIONS]
            ],
        }
        error_message: str | None = None
    else:
        status_value = AiStatus.FAILED.value
        structured_result = None
        error_message = _sanitize_error_code(result.error_code).value

    row = db.upsert(
        "ai_analysis",
        {
            "observationUuid": observation_uuid,
            "provider": result.provider,
            "model": result.model,
            "analysisType": AI_ANALYSIS_TYPE_SPECIES,
            "structuredResult": structured_result,
            "status": status_value,
            "startedAt": started_at_iso,
            "errorMessage": error_message,
        },
        on_conflict=("observationUuid", "analysisType"),
    )
    return project_ai_analysis(row)


def _load_first_stripped_photo(
    db: Any,
    storage: Any | None,
    observation_uuid: str,
) -> tuple[bytes | None, str | None]:
    if storage is None:
        return None, None
    media_rows = db.list_page(
        "observation_media",
        filters=[
            QueryFilter(column="observationUuid", operator="eq", value=observation_uuid),
            QueryFilter(column="archivedAt", operator="is", value=None),
            QueryFilter(column="exifStrippedAt", operator="is_not", value=None),
        ],
        columns=("uuid", "storagePath", "fileType", "exifStrippedAt", "createdAt"),
        order_by=[("createdAt", False), ("uuid", False)],
        offset=0,
        limit=1,
    )
    if not media_rows:
        return None, None
    first = media_rows[0]
    if not _is_exif_stripped(first.get("exifStrippedAt")):
        return None, None
    storage_path = first.get("storagePath")
    if not isinstance(storage_path, str) or not storage_path:
        return None, None
    try:
        obj = storage.download_object(storage_path)
    except (StorageError, Exception):
        _LOGGER.warning("AI Analysis failed to download EXIF-stripped photo; falling back to text-only")
        return None, None
    if not obj.content:
        return None, None
    mime_type = _optional_text(first.get("fileType")) or _optional_text(obj.content_type)
    if not mime_type:
        return None, None
    return obj.content, mime_type


def _is_exif_stripped(value: object) -> bool:
    if isinstance(value, datetime):
        return True
    return isinstance(value, str) and bool(value.strip())


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_utc_timestamp(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _utc_now(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return _utc_now(parsed)
    return None


def _window_retry_after(
    oldest: datetime | None,
    current: datetime,
    window_seconds: int,
) -> int:
    if oldest is None:
        return max(1, window_seconds)
    remaining = window_seconds - (current - oldest).total_seconds()
    return max(1, math.ceil(remaining))


def retry_species_suggestion(
    db: Any,
    storage: Any | None,
    *,
    observation_uuid: str,
    account_uuid: str,
    provider: SpeciesSuggestionProvider | None,
    rate_limiter: AiRateLimiter,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """Validate ownership/state/rate-limits, audit, and synchronously retry AI Analysis."""
    try:
        parsed_uuid = UUID(observation_uuid)
    except (ValueError, AttributeError) as error:
        raise AiRetryNotFoundError from error
    canonical_uuid = str(parsed_uuid)
    if canonical_uuid != observation_uuid.lower():
        raise AiRetryNotFoundError

    observation = db.get_one(
        "observation",
        filters=[
            QueryFilter(column="uuid", operator="eq", value=canonical_uuid),
            QueryFilter(column="archivedAt", operator="is", value=None),
        ],
        columns=_OBSERVATION_AI_COLUMNS,
    )
    if observation is None or observation.get("createdBy") != account_uuid:
        raise AiRetryNotFoundError

    if observation.get("status") not in _RETRYABLE_OBSERVATION_STATUSES:
        raise AiRetryInvalidStatusError

    existing_analysis = db.get_one(
        "ai_analysis",
        filters=[
            QueryFilter(column="observationUuid", operator="eq", value=canonical_uuid),
            QueryFilter(column="analysisType", operator="eq", value=AI_ANALYSIS_TYPE_SPECIES),
        ],
    )
    if existing_analysis is None or existing_analysis.get("status") != AiStatus.FAILED.value:
        raise AiRetryConflictError

    now = _utc_now(now_fn() if now_fn is not None else None)
    decision = rate_limiter.check_retry(
        db,
        account_uuid=account_uuid,
        existing_analysis=existing_analysis,
        now=now,
    )
    if not decision.allowed:
        raise AiRetryRateLimitedError(decision.retry_after_seconds or 1)

    record_audit_event(
        db,
        actor=account_uuid,
        action=AuditAction.AI_ANALYSIS_RETRIED,
        entity_type=AuditEntityType.OBSERVATION,
        entity_uuid=canonical_uuid,
    )

    return run_species_suggestion(
        db,
        storage,
        observation,
        provider=provider,
        rate_limiter=None,
        now_fn=lambda: now,
    )
