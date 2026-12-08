from __future__ import annotations

import base64
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app import create_app
from sentinel_api.ai_analysis import (
    AI_ANALYSIS_TYPE_SPECIES,
    AI_DISCLAIMER,
    AI_MODEL_DEFAULT,
    AI_PROVIDER_GEMINI,
    MAX_GEMINI_RESPONSE_BYTES,
    AiErrorCode,
    AiStatus,
    DatabaseAiRateLimiter,
    GeminiSpeciesSuggestionProvider,
    SpeciesSuggestion,
    SpeciesSuggestionInput,
    SpeciesSuggestionResult,
    project_ai_analysis,
    retry_species_suggestion,
    run_species_suggestion,
)
from sentinel_api.config import Settings
from sentinel_api.database import QueryFilter
from sentinel_api.jwt_verifier import Session
from sentinel_api.operation_codes import OperationCode
from sentinel_api.storage import StorageError, StorageObject


def _gemini_json_response(request: httpx.Request, payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps(payload)}],
                    }
                }
            ]
        },
        request=request,
    )


def test_gemini_provider_returns_validated_ranked_suggestions_with_inline_photo():
    seen: list[httpx.Request] = []
    photo_bytes = b"\xff\xd8\xff\xe0fake-jpeg-bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _gemini_json_response(
            request,
            {
                "suggestions": [
                    {
                        "commonName": "Philippine Tarsier",
                        "scientificName": "Carlito syrichta",
                        "confidence": 0.91,
                        "rationale": "Large forward-facing eyes and long tarsal bones.",
                    },
                    {
                        "commonName": "Philippine Flying Lemur",
                        "scientificName": None,
                        "confidence": 0.25,
                        "rationale": "Arboreal nocturnal mammal in Leyte forests.",
                    },
                ]
            },
        )

    provider = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-secret-key-123"),
        transport=httpx.MockTransport(handler),
    )
    result = provider.suggest(
        SpeciesSuggestionInput(
            wildlife_category="mammal",
            claimed_common_name="Tarsier",
            claimed_scientific_name="Carlito syrichta",
            description="Small nocturnal primate clinging to a branch.",
            habitat_notes="Secondary lowland forest",
            behavior_notes="Stationary on vertical sapling",
            photo_bytes=photo_bytes,
            photo_mime_type="image/jpeg",
        )
    )

    assert result.status == "completed"
    assert result.provider == AI_PROVIDER_GEMINI
    assert result.model == AI_MODEL_DEFAULT
    assert result.error_code is None
    assert len(result.suggestions) == 2
    assert result.suggestions[0].to_api_dict() == {
        "commonName": "Philippine Tarsier",
        "scientificName": "Carlito syrichta",
        "confidence": 0.91,
        "rationale": "Large forward-facing eyes and long tarsal bones.",
    }
    assert result.suggestions[1].scientific_name is None

    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST"
    assert f"/v1beta/models/{AI_MODEL_DEFAULT}:generateContent" in str(req.url)
    assert "gm-secret-key-123" not in str(req.url)
    assert req.headers["x-goog-api-key"] == "gm-secret-key-123"

    body = json.loads(req.content.decode())
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseSchema" in body["generationConfig"]
    parts = body["contents"][0]["parts"]
    inline_parts = [p for p in parts if "inlineData" in p]
    assert len(inline_parts) == 1
    assert inline_parts[0]["inlineData"]["mimeType"] == "image/jpeg"
    assert inline_parts[0]["inlineData"]["data"] == base64.b64encode(photo_bytes).decode("ascii")


def test_gemini_provider_accepts_empty_suggestions_and_caps_at_three():
    def empty_handler(request: httpx.Request) -> httpx.Response:
        return _gemini_json_response(request, {"suggestions": []})

    provider = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-key"),
        transport=httpx.MockTransport(empty_handler),
    )
    empty_res = provider.suggest(
        SpeciesSuggestionInput(wildlife_category="bird", description="Blurry silhouette")
    )
    assert empty_res.status == "completed"
    assert empty_res.suggestions == ()

    four_items = [
        {
            "commonName": f"Species {i}",
            "scientificName": f"Genus species{i}",
            "confidence": 0.8 - i * 0.1,
            "rationale": f"Reason {i}",
        }
        for i in range(4)
    ]
    provider_four = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-key"),
        transport=httpx.MockTransport(
            lambda req: _gemini_json_response(req, {"suggestions": four_items})
        ),
    )
    four_res = provider_four.suggest(
        SpeciesSuggestionInput(wildlife_category="bird", description="Colorful feathers")
    )
    assert four_res.status == "completed"
    assert len(four_res.suggestions) == 3


def test_gemini_provider_validates_api_key_at_construction_time():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiSpeciesSuggestionProvider(settings=Settings())


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("timeout", AiErrorCode.GEMINI_TIMEOUT),
        ("http_500", AiErrorCode.GEMINI_HTTP_ERROR),
        ("http_429", AiErrorCode.GEMINI_HTTP_ERROR),
        ("bad_json", AiErrorCode.GEMINI_INVALID_RESPONSE),
        ("missing_candidates", AiErrorCode.GEMINI_INVALID_RESPONSE),
        ("invalid_confidence", AiErrorCode.GEMINI_INVALID_RESPONSE),
        ("empty_common_name", AiErrorCode.GEMINI_INVALID_RESPONSE),
        ("missing_rationale", AiErrorCode.GEMINI_INVALID_RESPONSE),
    ],
)
def test_gemini_provider_maps_failures_to_closed_sanitized_error_codes(scenario, expected_code):
    def handler(request: httpx.Request) -> httpx.Response:
        if scenario == "timeout":
            raise httpx.ReadTimeout("internal timeout secret", request=request)
        if scenario == "http_500":
            return httpx.Response(500, json={"error": {"message": "internal error"}}, request=request)
        if scenario == "http_429":
            return httpx.Response(429, json={"error": {"message": "quota exceeded"}}, request=request)
        if scenario == "bad_json":
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "not-json{"}]}}]},
                request=request,
            )
        if scenario == "missing_candidates":
            return httpx.Response(200, json={"candidates": []}, request=request)
        if scenario == "invalid_confidence":
            return _gemini_json_response(
                request,
                {
                    "suggestions": [
                        {
                            "commonName": "Owl",
                            "scientificName": None,
                            "confidence": 1.5,
                            "rationale": "Out of range.",
                        }
                    ]
                },
            )
        if scenario == "empty_common_name":
            return _gemini_json_response(
                request,
                {
                    "suggestions": [
                        {
                            "commonName": "   ",
                            "scientificName": None,
                            "confidence": 0.5,
                            "rationale": "Blank name.",
                        }
                    ]
                },
            )
        if scenario == "missing_rationale":
            return _gemini_json_response(
                request,
                {
                    "suggestions": [
                        {
                            "commonName": "Owl",
                            "scientificName": None,
                            "confidence": 0.5,
                            "rationale": "",
                        }
                    ]
                },
            )
        raise AssertionError(f"Unhandled scenario: {scenario}")

    provider = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-key"),
        transport=httpx.MockTransport(handler),
    )
    result = provider.suggest(
        SpeciesSuggestionInput(wildlife_category="bird", description="Nocturnal call")
    )

    assert result.status == AiStatus.FAILED
    assert result.error_code == expected_code
    assert result.suggestions == ()


def test_gemini_provider_aborts_streaming_oversized_response_without_buffering_past_cap():
    chunk_size = 16_384
    total_chunks = 64  # 1 MiB total, well above MAX_GEMINI_RESPONSE_BYTES (256 KiB)
    yielded_chunks = 0

    class CountingStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal yielded_chunks
            for _ in range(total_chunks):
                yielded_chunks += 1
                yield b"a" * chunk_size

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=CountingStream(), request=request)

    provider = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-key"),
        transport=httpx.MockTransport(handler),
    )
    result = provider.suggest(
        SpeciesSuggestionInput(wildlife_category="bird", description="Large response test")
    )

    assert result.status == AiStatus.FAILED
    assert result.error_code == AiErrorCode.GEMINI_INVALID_RESPONSE
    assert result.suggestions == ()
    max_expected_chunks = (MAX_GEMINI_RESPONSE_BYTES // chunk_size) + 1
    assert yielded_chunks == max_expected_chunks
    assert yielded_chunks < total_chunks


def test_project_ai_analysis_enforces_server_disclaimer_and_hides_error_message():
    completed_row = {
        "uuid": "11111111-1111-4111-8111-111111111111",
        "observationUuid": "22222222-2222-4222-8222-222222222222",
        "analysisType": AI_ANALYSIS_TYPE_SPECIES,
        "status": "completed",
        "provider": AI_PROVIDER_GEMINI,
        "model": AI_MODEL_DEFAULT,
        "structuredResult": {
            "disclaimer": "MODEL TRIED TO OVERRIDE THIS",
            "suggestions": [
                {
                    "commonName": "Philippine Eagle",
                    "scientificName": "Pithecophaga jefferyi",
                    "confidence": 0.88,
                    "rationale": "Distinctive shaggy crest.",
                }
            ],
        },
        "errorMessage": None,
        "updatedAt": "2026-12-07T00:00:00+00:00",
    }
    projected = project_ai_analysis(completed_row)
    assert projected == {
        "id": "11111111-1111-4111-8111-111111111111",
        "observationId": "22222222-2222-4222-8222-222222222222",
        "analysisType": "species_suggestion",
        "status": "completed",
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "disclaimer": AI_DISCLAIMER,
        "suggestions": [
            {
                "commonName": "Philippine Eagle",
                "scientificName": "Pithecophaga jefferyi",
                "confidence": 0.88,
                "rationale": "Distinctive shaggy crest.",
            }
        ],
        "updatedAt": "2026-12-07T00:00:00+00:00",
    }
    assert "errorMessage" not in projected
    assert "error_message" not in projected

    failed_row = {
        **completed_row,
        "status": "failed",
        "errorMessage": "gemini_timeout",
    }
    failed_projected = project_ai_analysis(failed_row)
    assert failed_projected["status"] == "failed"
    assert failed_projected["disclaimer"] == AI_DISCLAIMER
    assert failed_projected["suggestions"] == []
    assert "errorMessage" not in failed_projected


class FakeAiDatabase:
    """In-memory test double for SupabaseDatabase supporting AI Analysis & Audit Log."""

    def __init__(
        self,
        tables: Mapping[str, list[dict[str, object]]] | None = None,
        *,
        current_notice_uuid: str | None = "99999999-9999-4999-8999-999999999999",
    ) -> None:
        self.tables: dict[str, list[dict[str, object]]] = {
            name: [dict(row) for row in rows]
            for name, rows in (tables or {}).items()
        }
        self._current_notice_uuid = current_notice_uuid

    def current_privacy_notice_uuid(self) -> str | None:
        return self._current_notice_uuid

    def get_by_uuid(
        self,
        table: str,
        row_uuid: str,
        *,
        columns: Sequence[str] | None = None,
    ) -> dict[str, object] | None:
        return self.get_one(table, filters={"uuid": row_uuid}, columns=columns)

    def get_one(
        self,
        table: str,
        *,
        filters: Mapping[str, object] | Sequence[QueryFilter],
        columns: Sequence[str] | None = None,
    ) -> dict[str, object] | None:
        rows = self.list_page(table, filters=filters, columns=columns, offset=0, limit=1)
        return rows[0] if rows else None

    def list_page(
        self,
        table: str,
        *,
        filters: Mapping[str, object] | Sequence[QueryFilter] | None = None,
        columns: Sequence[str] | None = None,
        order_by: str | Sequence[tuple[str, bool]] | None = None,
        descending: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        rows = [dict(row) for row in self.tables.get(table, [])]
        if filters:
            items: Sequence[QueryFilter] = (
                [QueryFilter(column=k, operator="eq", value=v) for k, v in filters.items()]
                if isinstance(filters, Mapping)
                else filters
            )
            rows = [row for row in rows if all(self._matches(row, flt) for flt in items)]
        if order_by is not None:
            clauses = [(order_by, descending)] if isinstance(order_by, str) else list(order_by)
            for col, is_desc in reversed(clauses):
                rows.sort(
                    key=lambda row, c=col: (row.get(c) is None, self._comparable(row.get(c))),
                    reverse=is_desc,
                )
        sliced = rows[offset : offset + limit]
        if columns is not None:
            col_set = set(columns)
            sliced = [{k: v for k, v in row.items() if k in col_set} for row in sliced]
        return sliced

    def insert(self, table: str, row: Mapping[str, object]) -> dict[str, object]:
        stored = dict(row)
        stored.setdefault("uuid", str(uuid4()))
        stored.setdefault("createdAt", datetime.now(timezone.utc).isoformat())
        self.tables.setdefault(table, []).append(stored)
        return dict(stored)

    def upsert(
        self,
        table: str,
        row: Mapping[str, object],
        *,
        on_conflict: str | Sequence[str],
    ) -> dict[str, object]:
        cols = [c.strip() for c in on_conflict.split(",")] if isinstance(on_conflict, str) else list(on_conflict)
        table_rows = self.tables.setdefault(table, [])
        now_iso = datetime.now(timezone.utc).isoformat()
        for existing in table_rows:
            if all(existing.get(col) == row.get(col) for col in cols):
                existing.update(row)
                existing["updatedAt"] = now_iso
                return dict(existing)
        created = dict(row)
        created.setdefault("uuid", str(uuid4()))
        created.setdefault("createdAt", now_iso)
        created["updatedAt"] = now_iso
        table_rows.append(created)
        return dict(created)

    @staticmethod
    def _matches(row: dict[str, object], flt: QueryFilter) -> bool:
        val = row.get(flt.column)
        if flt.operator == "eq":
            return val == flt.value
        if flt.operator == "neq":
            return val != flt.value
        if flt.operator == "is":
            return val is flt.value
        if flt.operator == "is_not":
            return val is not flt.value
        if flt.operator == "in":
            return val in flt.value  # type: ignore[operator]
        if flt.operator == "gte":
            return val is not None and FakeAiDatabase._comparable(val) >= FakeAiDatabase._comparable(flt.value)
        if flt.operator == "gt":
            return val is not None and FakeAiDatabase._comparable(val) > FakeAiDatabase._comparable(flt.value)
        if flt.operator == "lte":
            return val is not None and FakeAiDatabase._comparable(val) <= FakeAiDatabase._comparable(flt.value)
        if flt.operator == "lt":
            return val is not None and FakeAiDatabase._comparable(val) < FakeAiDatabase._comparable(flt.value)
        raise AssertionError(f"Unsupported filter operator: {flt.operator}")

    @staticmethod
    def _comparable(value: object) -> object:
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    return parsed.astimezone(timezone.utc)
            except ValueError:
                pass
        return value


class FakeStorage:
    def __init__(
        self,
        objects: Mapping[str, StorageObject] | None = None,
        *,
        fail_download: bool = False,
    ) -> None:
        self._objects = dict(objects or {})
        self._fail_download = fail_download
        self.downloaded_paths: list[str] = []

    def download_object(self, path: str) -> StorageObject:
        self.downloaded_paths.append(path)
        if self._fail_download:
            raise StorageError("storage unavailable")
        if path not in self._objects:
            raise StorageError("object missing")
        return self._objects[path]


class CapturingProvider:
    provider_name = AI_PROVIDER_GEMINI
    model_name = AI_MODEL_DEFAULT

    def __init__(self, result: SpeciesSuggestionResult | None = None) -> None:
        self.requests: list[SpeciesSuggestionInput] = []
        self._result = result or SpeciesSuggestionResult(
            status="completed",
            suggestions=(
                SpeciesSuggestion(
                    common_name="Philippine Tarsier",
                    scientific_name="Carlito syrichta",
                    confidence=0.92,
                    rationale="Distinctive nocturnal primate morphology.",
                ),
            ),
        )

    def suggest(self, request: SpeciesSuggestionInput) -> SpeciesSuggestionResult:
        self.requests.append(request)
        return self._result


OBS_UUID = "11111111-1111-4111-8111-111111111111"
USER_UUID = "22222222-2222-4222-8222-222222222222"


def _sample_observation(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "uuid": OBS_UUID,
        "wildlifeCategory": "mammal",
        "claimedCommonName": "Tarsier",
        "claimedScientificName": "Carlito syrichta",
        "description": "Perched on a small tree trunk at dusk.",
        "habitatNotes": "Lowland forest edge",
        "behaviorNotes": "Turning head 180 degrees",
        "exactLocation": {"type": "Point", "coordinates": [124.8, 10.7]},
        "publicLocation": {"type": "Point", "coordinates": [124.8, 10.7]},
        "createdBy": USER_UUID,
        "status": "pending",
        "archivedAt": None,
    }
    base.update(overrides)
    return base


def test_run_species_suggestion_includes_only_earliest_exif_stripped_photo_and_zero_pii():
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode()))
        return _gemini_json_response(
            request,
            {
                "suggestions": [
                    {
                        "commonName": "Philippine Tarsier",
                        "scientificName": "Carlito syrichta",
                        "confidence": 0.9,
                        "rationale": "Matches eyes and digits.",
                    }
                ]
            },
        )

    db = FakeAiDatabase(
        {
            "observation_media": [
                {
                    "uuid": "media-unstripped",
                    "observationUuid": OBS_UUID,
                    "storagePath": "observations/media-unstripped",
                    "fileType": "image/jpeg",
                    "exifStrippedAt": None,
                    "archivedAt": None,
                    "createdAt": "2026-12-07T00:00:01+00:00",
                },
                {
                    "uuid": "media-stripped-2",
                    "observationUuid": OBS_UUID,
                    "storagePath": "observations/media-stripped-2",
                    "fileType": "image/png",
                    "exifStrippedAt": "2026-12-07T00:00:05+00:00",
                    "archivedAt": None,
                    "createdAt": "2026-12-07T00:00:04+00:00",
                },
                {
                    "uuid": "media-stripped-1",
                    "observationUuid": OBS_UUID,
                    "storagePath": "observations/media-stripped-1",
                    "fileType": "image/jpeg",
                    "exifStrippedAt": "2026-12-07T00:00:03+00:00",
                    "archivedAt": None,
                    "createdAt": "2026-12-07T00:00:02+00:00",
                },
            ]
        }
    )
    storage = FakeStorage(
        {
            "observations/media-stripped-1": StorageObject(
                content=b"clean-photo-1", content_type="image/jpeg"
            ),
            "observations/media-stripped-2": StorageObject(
                content=b"clean-photo-2", content_type="image/png"
            ),
        }
    )
    provider = GeminiSpeciesSuggestionProvider(
        settings=Settings(gemini_api_key="gm-secret"),
        transport=httpx.MockTransport(handler),
    )

    obs = _sample_observation(
        displayName="Secret Contributor Name",
        email="secret@example.com",
    )
    view = run_species_suggestion(db, storage, obs, provider=provider)

    assert view["status"] == "completed"
    assert view["disclaimer"] == AI_DISCLAIMER
    assert len(view["suggestions"]) == 1
    assert storage.downloaded_paths == ["observations/media-stripped-1"]

    serialized_request = json.dumps(seen_payloads[0])
    assert "124.8" not in serialized_request
    assert "10.7" not in serialized_request
    assert USER_UUID not in serialized_request
    assert "Secret Contributor Name" not in serialized_request
    assert "secret@example.com" not in serialized_request
    assert "media-unstripped" not in serialized_request


def test_run_species_suggestion_falls_back_to_text_only_when_storage_download_fails():
    db = FakeAiDatabase(
        {
            "observation_media": [
                {
                    "uuid": "media-1",
                    "observationUuid": OBS_UUID,
                    "storagePath": "observations/media-1",
                    "fileType": "image/jpeg",
                    "exifStrippedAt": "2026-12-07T00:00:03+00:00",
                    "archivedAt": None,
                    "createdAt": "2026-12-07T00:00:02+00:00",
                }
            ]
        }
    )
    storage = FakeStorage(fail_download=True)
    provider = CapturingProvider()

    view = run_species_suggestion(db, storage, _sample_observation(), provider=provider)

    assert view["status"] == "completed"
    assert len(provider.requests) == 1
    assert provider.requests[0].photo_bytes is None
    assert provider.requests[0].description == "Perched on a small tree trunk at dusk."


def test_run_species_suggestion_records_insufficient_input_without_calling_provider():
    db = FakeAiDatabase({"observation_media": []})
    storage = FakeStorage()
    provider = CapturingProvider()

    minimal_obs = _sample_observation(
        claimedCommonName=None,
        claimedScientificName="",
        description="   ",
        habitatNotes=None,
        behaviorNotes=None,
    )
    view = run_species_suggestion(db, storage, minimal_obs, provider=provider)

    assert view["status"] == "failed"
    assert view["suggestions"] == []
    assert view["disclaimer"] == AI_DISCLAIMER
    assert "errorMessage" not in view
    assert provider.requests == []
    stored = db.tables["ai_analysis"][0]
    assert stored["status"] == "failed"
    assert stored["errorMessage"] == "gemini_insufficient_input"
    assert stored["structuredResult"] is None
    assert stored["startedAt"] is None


def test_run_species_suggestion_records_rate_limited_non_blocking_when_global_rpm_exceeded():
    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
    recent_rows = [
        {
            "uuid": f"ai-{i}",
            "observationUuid": f"obs-{i}",
            "analysisType": AI_ANALYSIS_TYPE_SPECIES,
            "status": "completed",
            "startedAt": (now - timedelta(seconds=10 + i)).isoformat(),
        }
        for i in range(10)
    ]
    db = FakeAiDatabase(
        {
            "observation": [_sample_observation()],
            "ai_analysis": recent_rows,
            "audit_log": [],
        }
    )
    storage = FakeStorage()
    provider = CapturingProvider()
    limiter = DatabaseAiRateLimiter()

    view = run_species_suggestion(
        db,
        storage,
        _sample_observation(),
        provider=provider,
        rate_limiter=limiter,
        now_fn=lambda: now,
    )

    assert view["status"] == "failed"
    assert view["suggestions"] == []
    assert provider.requests == []
    persisted = [r for r in db.tables["ai_analysis"] if r["observationUuid"] == OBS_UUID][0]
    assert persisted["errorMessage"] == "gemini_rate_limited"
    assert persisted["startedAt"] is None

    # Once the global RPM window clears, the rate-limited submission can be retried
    # immediately without waiting for a 60s per-Observation cooldown.
    db.tables["ai_analysis"] = [persisted]
    retry_now = now + timedelta(seconds=5)
    retried = retry_species_suggestion(
        db,
        storage,
        observation_uuid=OBS_UUID,
        account_uuid=USER_UUID,
        provider=provider,
        rate_limiter=limiter,
        now_fn=lambda: retry_now,
    )
    assert retried["status"] == "completed"
    assert len(provider.requests) == 1
    updated = [r for r in db.tables["ai_analysis"] if r["observationUuid"] == OBS_UUID][0]
    assert updated["startedAt"] == retry_now.isoformat()


def test_run_species_suggestion_records_not_configured_without_started_at_when_provider_missing():
    db = FakeAiDatabase({"observation_media": []})
    storage = FakeStorage()

    view = run_species_suggestion(db, storage, _sample_observation(), provider=None)

    assert view["status"] == "failed"
    assert view["suggestions"] == []
    assert view["disclaimer"] == AI_DISCLAIMER
    stored = db.tables["ai_analysis"][0]
    assert stored["status"] == "failed"
    assert stored["errorMessage"] == AiErrorCode.GEMINI_NOT_CONFIGURED.value
    assert stored["startedAt"] is None


def test_database_rate_limiter_enforces_cooldown_contributor_quota_and_global_rpm():
    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
    limiter = DatabaseAiRateLimiter()

    # 1. Per-Observation 60s cooldown
    db_empty = FakeAiDatabase()
    decision = limiter.check_retry(
        db_empty,
        account_uuid=USER_UUID,
        existing_analysis={"startedAt": (now - timedelta(seconds=20)).isoformat()},
        now=now,
    )
    assert not decision.allowed
    assert decision.retry_after_seconds == 40

    # 2. Per-Contributor 5/hour quota
    db_quota = FakeAiDatabase(
        {
            "audit_log": [
                {
                    "uuid": f"audit-{i}",
                    "action": "ai_analysis.retried",
                    "entityType": "observation",
                    "entityUuid": OBS_UUID,
                    "createdBy": USER_UUID,
                    "createdAt": (now - timedelta(minutes=10 + i)).isoformat(),
                }
                for i in range(5)
            ]
        }
    )
    decision_quota = limiter.check_retry(
        db_quota,
        account_uuid=USER_UUID,
        existing_analysis={"startedAt": (now - timedelta(seconds=120)).isoformat()},
        now=now,
    )
    assert not decision_quota.allowed
    assert decision_quota.retry_after_seconds is not None
    assert decision_quota.retry_after_seconds >= 1

    # 3. Global 10 RPM cap
    db_rpm = FakeAiDatabase(
        {
            "ai_analysis": [
                {
                    "uuid": f"ai-{i}",
                    "observationUuid": f"obs-{i}",
                    "analysisType": AI_ANALYSIS_TYPE_SPECIES,
                    "startedAt": (now - timedelta(seconds=5 + i)).isoformat(),
                }
                for i in range(10)
            ]
        }
    )
    decision_rpm = limiter.check_retry(
        db_rpm,
        account_uuid=USER_UUID,
        existing_analysis={"startedAt": (now - timedelta(seconds=120)).isoformat()},
        now=now,
    )
    assert not decision_rpm.allowed
    assert decision_rpm.retry_after_seconds is not None
    assert decision_rpm.retry_after_seconds >= 1

    # 4. Allowed when all limits are clear
    decision_ok = limiter.check_retry(
        db_empty,
        account_uuid=USER_UUID,
        existing_analysis={"startedAt": (now - timedelta(seconds=61)).isoformat()},
        now=now,
    )
    assert decision_ok.allowed
    assert decision_ok.retry_after_seconds is None


OTHER_USER_UUID = "33333333-3333-4333-8333-333333333333"
NOTICE_UUID = "99999999-9999-4999-8999-999999999999"


def _consented_profile(account_uuid: str = USER_UUID, *, consented: bool = True) -> dict[str, object]:
    return {
        "uuid": account_uuid,
        "displayName": "Field Biologist",
        "role": "contributor",
        "publicAttributionEnabled": True,
        "consentNoticeUuid": NOTICE_UUID if consented else None,
        "consentGivenAt": "2026-12-01T00:00:00+00:00" if consented else None,
        "licenseAcceptedAt": "2026-12-01T00:00:00+00:00" if consented else None,
        "archivedAt": None,
    }


def _failed_ai_row(
    *,
    observation_uuid: str = OBS_UUID,
    status: str = "failed",
    started_at: str = "2026-12-01T00:00:00+00:00",
    error_message: str | None = "gemini_timeout",
) -> dict[str, object]:
    return {
        "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "observationUuid": observation_uuid,
        "analysisType": AI_ANALYSIS_TYPE_SPECIES,
        "provider": AI_PROVIDER_GEMINI,
        "model": AI_MODEL_DEFAULT,
        "status": status,
        "structuredResult": None,
        "startedAt": started_at,
        "errorMessage": error_message,
        "updatedAt": started_at,
    }


def _make_retry_client(
    db: FakeAiDatabase,
    *,
    provider: object | None = None,
    storage: object | None = None,
    rate_limiter: object | None = None,
    account_uuid: str = USER_UUID,
):
    def verifier(token: str) -> Session | None:
        if token == "valid-token":
            return Session(account_uuid=account_uuid, access_token=token)
        return None

    app = create_app(
        Settings.from_environment({}),
        verifier=verifier,
        db=db,
        storage=storage or FakeStorage(),
        ai_provider=provider or CapturingProvider(),
        ai_rate_limiter=rate_limiter or DatabaseAiRateLimiter(),
    )
    return app.test_client()


def test_retry_endpoint_requires_auth_and_current_consent():
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile(consented=False)],
            "observation": [_sample_observation()],
            "ai_analysis": [_failed_ai_row()],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    client = _make_retry_client(db)

    unauth = client.post(f"/v1/me/observations/{OBS_UUID}/ai/retry")
    assert unauth.status_code == 401
    assert unauth.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value

    no_consent = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert no_consent.status_code == 403
    assert no_consent.get_json()["feedback"]["opCode"] == OperationCode.CONSENT_REQUIRED.value


def test_retry_endpoint_returns_404_for_invalid_uuid_missing_archived_or_unowned():
    archived_obs = _sample_observation(
        uuid="44444444-4444-4444-8444-444444444444",
        archivedAt="2026-12-05T00:00:00+00:00",
    )
    other_obs = _sample_observation(
        uuid="55555555-5555-4555-8555-555555555555",
        createdBy=OTHER_USER_UUID,
    )
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [archived_obs, other_obs],
            "ai_analysis": [
                _failed_ai_row(observation_uuid="44444444-4444-4444-8444-444444444444"),
                _failed_ai_row(observation_uuid="55555555-5555-4555-8555-555555555555"),
            ],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    client = _make_retry_client(db)
    headers = {"Authorization": "Bearer valid-token"}

    for target in (
        "not-a-uuid",
        "66666666-6666-4666-8666-666666666666",
        "44444444-4444-4444-8444-444444444444",
        "55555555-5555-4555-8555-555555555555",
    ):
        resp = client.post(f"/v1/me/observations/{target}/ai/retry", headers=headers)
        assert resp.status_code == 404
        assert resp.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value


@pytest.mark.parametrize("terminal_status", ["approved", "rejected", "withdrawn"])
def test_retry_endpoint_rejects_terminal_observation_status_with_409(terminal_status):
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status=terminal_status)],
            "ai_analysis": [_failed_ai_row()],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    client = _make_retry_client(db)
    resp = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 409
    assert resp.get_json()["feedback"]["opCode"] == OperationCode.INVALID_STATUS_TRANSITION.value


@pytest.mark.parametrize("ai_status", [None, "completed", "pending", "processing"])
def test_retry_endpoint_rejects_missing_or_non_failed_ai_analysis_with_409(ai_status):
    ai_rows = [] if ai_status is None else [_failed_ai_row(status=ai_status)]
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": ai_rows,
        },
        current_notice_uuid=NOTICE_UUID,
    )
    client = _make_retry_client(db)
    resp = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 409
    assert resp.get_json()["feedback"]["opCode"] == OperationCode.CONFLICT.value


def test_retry_endpoint_returns_429_with_retry_after_without_calling_provider_or_auditing():
    recent_started = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    initial_row = _failed_ai_row(started_at=recent_started, error_message="gemini_timeout")
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": [initial_row],
            "audit_log": [],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    provider = CapturingProvider()
    client = _make_retry_client(db, provider=provider)

    resp = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 429
    assert resp.get_json()["feedback"]["opCode"] == OperationCode.RATE_LIMITED.value
    retry_after = int(resp.headers["Retry-After"])
    assert retry_after >= 1
    assert provider.requests == []
    assert db.tables["audit_log"] == []
    assert db.tables["ai_analysis"][0]["startedAt"] == recent_started
    assert db.tables["ai_analysis"][0]["status"] == "failed"


@pytest.mark.parametrize("allowed_status", ["pending", "claimed", "needs_changes"])
def test_retry_endpoint_succeeds_for_active_observation_and_records_audit_event(allowed_status):
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status=allowed_status)],
            "ai_analysis": [_failed_ai_row()],
            "audit_log": [],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    provider = CapturingProvider()
    client = _make_retry_client(db, provider=provider)

    resp = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["feedback"]["opCode"] == OperationCode.AI_ANALYSIS_COMPLETED.value
    data = body["data"]
    assert data["observationId"] == OBS_UUID
    assert data["status"] == "completed"
    assert data["disclaimer"] == AI_DISCLAIMER
    assert len(data["suggestions"]) == 1
    assert "errorMessage" not in data

    assert len(db.tables["audit_log"]) == 1
    audit_entry = db.tables["audit_log"][0]
    assert audit_entry["action"] == "ai_analysis.retried"
    assert audit_entry["entityType"] == "observation"
    assert audit_entry["entityUuid"] == OBS_UUID
    assert audit_entry["createdBy"] == USER_UUID


def test_retry_endpoint_returns_200_ai_analysis_unavailable_when_provider_fails():
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": [_failed_ai_row()],
            "audit_log": [],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    failing_provider = CapturingProvider(
        result=SpeciesSuggestionResult(status="failed", error_code="gemini_timeout")
    )
    client = _make_retry_client(db, provider=failing_provider)

    resp = client.post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["feedback"]["opCode"] == OperationCode.AI_ANALYSIS_UNAVAILABLE.value
    data = body["data"]
    assert data["status"] == "failed"
    assert data["suggestions"] == []
    assert data["disclaimer"] == AI_DISCLAIMER
    assert "errorMessage" not in data
    assert len(db.tables["audit_log"]) == 1


def test_retry_endpoint_degrades_gracefully_when_gemini_api_key_is_unconfigured():
    db = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": [_failed_ai_row()],
            "audit_log": [],
        },
        current_notice_uuid=NOTICE_UUID,
    )

    def verifier(token: str) -> Session | None:
        if token == "valid-token":
            return Session(account_uuid=USER_UUID, access_token=token)
        return None

    app = create_app(
        Settings.from_environment({}),
        verifier=verifier,
        db=db,
        storage=FakeStorage(),
        ai_provider=None,
        ai_rate_limiter=DatabaseAiRateLimiter(),
    )
    resp = app.test_client().post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["feedback"]["opCode"] == OperationCode.AI_ANALYSIS_UNAVAILABLE.value
    assert body["data"]["status"] == AiStatus.FAILED.value
    assert body["data"]["suggestions"] == []
    assert body["data"]["disclaimer"] == AI_DISCLAIMER
    assert "errorMessage" not in body["data"]
    stored = db.tables["ai_analysis"][0]
    assert stored["errorMessage"] == AiErrorCode.GEMINI_NOT_CONFIGURED.value
    assert stored["startedAt"] is None


def test_run_species_suggestion_excludes_unstripped_photo_and_fails_if_no_text():
    db = FakeAiDatabase(
        {
            "observation_media": [
                {
                    "uuid": "media-unstripped",
                    "observationUuid": OBS_UUID,
                    "storagePath": "observations/media-unstripped",
                    "fileType": "image/jpeg",
                    "exifStrippedAt": None,
                    "archivedAt": None,
                    "createdAt": "2026-12-07T00:00:01+00:00",
                }
            ]
        }
    )
    storage = FakeStorage(
        {
            "observations/media-unstripped": StorageObject(
                content=b"raw-exif-gps-bytes", content_type="image/jpeg"
            )
        }
    )
    provider = CapturingProvider()
    minimal_obs = _sample_observation(
        claimedCommonName=None,
        claimedScientificName=None,
        description=None,
        habitatNotes=None,
        behaviorNotes=None,
    )

    view = run_species_suggestion(db, storage, minimal_obs, provider=provider)

    assert view["status"] == "failed"
    assert storage.downloaded_paths == []
    assert provider.requests == []
    assert db.tables["ai_analysis"][0]["errorMessage"] == "gemini_insufficient_input"


def test_retry_endpoint_returns_429_on_contributor_hourly_quota_and_global_rpm():
    now = datetime.now(timezone.utc)
    old_started = (now - timedelta(minutes=5)).isoformat()

    db_quota = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": [_failed_ai_row(started_at=old_started)],
            "audit_log": [
                {
                    "uuid": f"audit-{i}",
                    "action": "ai_analysis.retried",
                    "entityType": "observation",
                    "entityUuid": OBS_UUID,
                    "createdBy": USER_UUID,
                    "createdAt": (now - timedelta(minutes=5 + i)).isoformat(),
                }
                for i in range(5)
            ],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    provider_quota = CapturingProvider()
    resp_quota = _make_retry_client(db_quota, provider=provider_quota).post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_quota.status_code == 429
    assert resp_quota.get_json()["feedback"]["opCode"] == OperationCode.RATE_LIMITED.value
    assert int(resp_quota.headers["Retry-After"]) >= 1
    assert provider_quota.requests == []
    assert len(db_quota.tables["audit_log"]) == 5

    db_rpm = FakeAiDatabase(
        {
            "profile": [_consented_profile()],
            "observation": [_sample_observation(status="pending")],
            "ai_analysis": [
                _failed_ai_row(started_at=old_started),
                *[
                    {
                        "uuid": f"ai-global-{i}",
                        "observationUuid": f"77777777-7777-4777-8777-77777777770{i}",
                        "analysisType": AI_ANALYSIS_TYPE_SPECIES,
                        "status": "completed",
                        "startedAt": (now - timedelta(seconds=5 + i)).isoformat(),
                    }
                    for i in range(10)
                ],
            ],
            "audit_log": [],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    provider_rpm = CapturingProvider()
    resp_rpm = _make_retry_client(db_rpm, provider=provider_rpm).post(
        f"/v1/me/observations/{OBS_UUID}/ai/retry",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_rpm.status_code == 429
    assert resp_rpm.get_json()["feedback"]["opCode"] == OperationCode.RATE_LIMITED.value
    assert int(resp_rpm.headers["Retry-After"]) >= 1
    assert provider_rpm.requests == []
    assert db_rpm.tables["audit_log"] == []


def test_public_endpoints_never_expose_ai_analysis_even_when_completed():
    taxon_uuid = "88888888-8888-4888-8888-888888888888"
    approved_obs = {
        **_sample_observation(status="approved"),
        "taxonUuid": taxon_uuid,
        "observedAt": "2026-12-01T02:00:00+00:00",
        "locationPrecision": "exact",
    }
    completed_ai = {
        **_failed_ai_row(status="completed", error_message=None),
        "structuredResult": {
            "disclaimer": AI_DISCLAIMER,
            "suggestions": [
                {
                    "commonName": "Philippine Tarsier",
                    "scientificName": "Carlito syrichta",
                    "confidence": 0.95,
                    "rationale": "Internal AI suggestion.",
                }
            ],
        },
    }
    db = FakeAiDatabase(
        {
            "taxon": [
                {
                    "uuid": taxon_uuid,
                    "commonName": "Philippine Tarsier",
                    "scientificName": "Carlito syrichta",
                    "category": "mammal",
                    "isSensitiveDefault": False,
                    "archivedAt": None,
                }
            ],
            "profile": [_consented_profile()],
            "observation": [approved_obs],
            "observation_media": [],
            "ai_analysis": [completed_ai],
        },
        current_notice_uuid=NOTICE_UUID,
    )
    client = _make_retry_client(db)

    list_resp = client.get("/v1/observations")
    assert list_resp.status_code == 200
    list_item = list_resp.get_json()["data"][0]
    assert "aiAnalysis" not in list_item
    assert "ai_analysis" not in list_item
    assert "suggestions" not in list_item
    assert "disclaimer" not in list_item

    detail_resp = client.get(f"/v1/observations/{OBS_UUID}")
    assert detail_resp.status_code == 200
    detail = detail_resp.get_json()["data"]
    assert "aiAnalysis" not in detail
    assert "ai_analysis" not in detail
    assert "suggestions" not in detail
    assert "disclaimer" not in detail



