from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from app import create_app
from sentinel_api.config import Settings
from sentinel_api.database import ConsentRejectedByDatabaseError, QueryFilter
from sentinel_api.jwt_verifier import Session
from sentinel_api.operation_codes import OperationCode

NOTICE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REVIEWER = "11111111-1111-4111-8111-111111111111"
REVIEWER2 = "12121212-1212-4121-8121-121212121212"
ADMIN = "13131313-1313-4131-8131-131313131313"
UNCONSENTED_REVIEWER = "14141414-1414-4141-8141-141414141414"
AUTHOR = "21212121-2121-4212-8212-212121212121"
AUTHOR2 = "22222222-2222-4222-8222-222222222222"
TAXON = "33333333-3333-4333-8333-333333333333"

OBS_OLD = "40000000-0000-4000-8000-000000000001"
OBS_NEW = "40000000-0000-4000-8000-000000000002"
OBS_CLAIMED = "40000000-0000-4000-8000-000000000003"
OBS_OWN = "40000000-0000-4000-8000-000000000004"
OBS_APPROVED = "40000000-0000-4000-8000-000000000005"
OBS_NEEDS_CHANGES = "40000000-0000-4000-8000-000000000006"
OBS_ARCHIVED = "40000000-0000-4000-8000-000000000007"
OBS_ERASED = "40000000-0000-4000-8000-000000000008"
MISSING = "49999999-9999-4999-8999-999999999999"


def _profile(uuid: str, name: str, role: str, *, consented: bool = True) -> dict[str, Any]:
    time = "2026-11-02T08:00:00+00:00" if consented else None
    return {
        "uuid": uuid,
        "displayName": name,
        "role": role,
        "publicAttributionEnabled": True,
        "consentNoticeUuid": NOTICE if consented else None,
        "consentGivenAt": time,
        "licenseAcceptedAt": time,
        "archivedAt": None,
    }


def _observation(uuid: str, *, status: str, created_by: str | None, submitted_at: str, **extra) -> dict[str, Any]:
    row = {
        "uuid": uuid,
        "taxonUuid": None,
        "claimedCommonName": "Kingfisher?",
        "claimedScientificName": None,
        "wildlifeCategory": "bird",
        "observedAt": "2026-12-01T01:00:00+00:00",
        "description": "Near the river",
        "habitatNotes": "Mangrove",
        "behaviorNotes": "Diving",
        "exactLocation": {"type": "Point", "coordinates": [124.8, 10.7]},
        "locationAccuracyM": 8,
        "isSensitive": False,
        "status": status,
        "claimedBy": None,
        "submittedAt": submitted_at,
        "statusChangedAt": submitted_at,
        "createdBy": created_by,
        "archivedAt": None,
    }
    row.update(extra)
    return row


def _media(uuid: str, observation_uuid: str, *, stripped: bool, created_at: str) -> dict[str, Any]:
    return {
        "uuid": uuid,
        "observationUuid": observation_uuid,
        "storagePath": f"observations/{uuid}",
        "fileType": "image/jpeg",
        "fileSize": 1000,
        "exifStrippedAt": "2026-12-01T02:00:00+00:00" if stripped else None,
        "createdAt": created_at,
        "archivedAt": None,
    }


def _matches(row: dict[str, Any], item: QueryFilter) -> bool:
    value = row.get(item.column)
    if item.operator == "eq":
        return value == item.value
    if item.operator == "neq":
        return value is not None and value != item.value  # PostgREST drops NULLs
    if item.operator == "in":
        return value in item.value
    if item.operator == "is":
        return value is item.value
    if item.operator == "is_not":
        return value is not item.value
    raise AssertionError(f"unexpected operator {item.operator}")


class FakeDatabase:
    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "profile": [
                _profile(REVIEWER, "Rev One", "reviewer"),
                _profile(REVIEWER2, "Rev Two", "reviewer"),
                _profile(ADMIN, "Admin", "administrator"),
                _profile(UNCONSENTED_REVIEWER, "Rev New", "reviewer", consented=False),
                _profile(AUTHOR, "Ana", "contributor"),
                _profile(AUTHOR2, "Ben", "contributor"),
            ],
            "observation": [
                _observation(OBS_NEW, status="pending", created_by=AUTHOR2, submitted_at="2026-12-05T00:00:00+00:00"),
                _observation(OBS_OLD, status="pending", created_by=AUTHOR, submitted_at="2026-12-01T00:00:00+00:00"),
                _observation(
                    OBS_CLAIMED,
                    status="claimed",
                    created_by=AUTHOR,
                    submitted_at="2026-12-03T00:00:00+00:00",
                    claimedBy=REVIEWER2,
                    taxonUuid=TAXON,
                ),
                _observation(OBS_OWN, status="pending", created_by=REVIEWER, submitted_at="2026-11-30T00:00:00+00:00"),
                _observation(OBS_APPROVED, status="approved", created_by=AUTHOR, submitted_at="2026-11-01T00:00:00+00:00"),
                _observation(OBS_NEEDS_CHANGES, status="needs_changes", created_by=AUTHOR, submitted_at="2026-11-02T00:00:00+00:00"),
                _observation(
                    OBS_ARCHIVED,
                    status="pending",
                    created_by=AUTHOR,
                    submitted_at="2026-11-03T00:00:00+00:00",
                    archivedAt="2026-12-02T00:00:00+00:00",
                ),
                _observation(OBS_ERASED, status="approved", created_by=None, submitted_at="2026-10-01T00:00:00+00:00"),
            ],
            "taxon": [
                {
                    "uuid": TAXON,
                    "commonName": "Common Kingfisher",
                    "scientificName": "Alcedo atthis",
                    "category": "bird",
                    "isSensitiveDefault": False,
                }
            ],
            "observation_media": [
                _media("50000000-0000-4000-8000-000000000001", OBS_OLD, stripped=True, created_at="2026-12-01T01:00:00+00:00"),
                _media("50000000-0000-4000-8000-000000000002", OBS_OLD, stripped=True, created_at="2026-12-01T01:05:00+00:00"),
                _media("50000000-0000-4000-8000-000000000003", OBS_OLD, stripped=False, created_at="2026-12-01T01:10:00+00:00"),
                _media("50000000-0000-4000-8000-000000000004", OBS_NEW, stripped=False, created_at="2026-12-05T01:00:00+00:00"),
            ],
            "ai_analysis": [
                {
                    "uuid": "60000000-0000-4000-8000-000000000001",
                    "observationUuid": OBS_OLD,
                    "analysisType": "species_suggestion",
                    "status": "completed",
                    "provider": "gemini",
                    "model": "gemini-2.5-flash",
                    "structuredResult": {
                        "suggestions": [
                            {
                                "commonName": "Common Kingfisher",
                                "scientificName": "Alcedo atthis",
                                "confidence": 0.8,
                                "rationale": "Blue back, orange belly.",
                            }
                        ]
                    },
                    "updatedAt": "2026-12-01T03:00:00+00:00",
                }
            ],
            "review_event": [
                {
                    "observationUuid": OBS_OLD,
                    "action": "unclaim",
                    "reason": None,
                    "corrections": None,
                    "previousStatus": "claimed",
                    "newStatus": "pending",
                    "createdBy": REVIEWER2,
                    "createdAt": "2026-12-02T09:00:00+00:00",
                },
                {
                    "observationUuid": OBS_OLD,
                    "action": "claim",
                    "reason": None,
                    "corrections": None,
                    "previousStatus": "pending",
                    "newStatus": "claimed",
                    "createdBy": REVIEWER,
                    "createdAt": "2026-12-02T08:00:00+00:00",
                },
            ],
        }
        self.review_calls: list[dict[str, Any]] = []
        self.review_result: dict[str, Any] | None = None
        self.review_error: Exception | None = None

    def current_privacy_notice_uuid(self) -> str:
        return NOTICE

    def get_by_uuid(self, table: str, row_uuid: str, *, columns=None):
        assert table == "profile"
        for row in self.tables["profile"]:
            if row["uuid"] == row_uuid:
                return copy.deepcopy(row)
        return None

    def list_page(self, table, *, filters=None, columns=None, order_by=None, descending=False, offset=0, limit=50):
        assert 1 <= limit <= 100
        rows = [row for row in self.tables[table] if all(_matches(row, f) for f in filters or [])]
        for column, is_desc in reversed(list(order_by or [])):
            rows.sort(key=lambda row: str(row.get(column) or ""), reverse=is_desc)
        rows = rows[offset : offset + limit]
        if columns is not None:
            rows = [{column: row.get(column) for column in columns} for row in rows]
        return copy.deepcopy(rows)

    def get_one(self, table, *, filters, columns=None):
        rows = self.list_page(table, filters=filters, columns=columns, limit=1)
        return rows[0] if rows else None

    def apply_review_action(self, **kwargs):
        self.review_calls.append(kwargs)
        if self.review_error is not None:
            raise self.review_error
        if self.review_result is not None:
            return dict(self.review_result)
        return {
            "claim": {"outcome": "claimed", "replayed": False, "status": "under_review"},
            "unclaim": {"outcome": "unclaimed", "status": "submitted"},
            "approve": {"outcome": "approved", "status": "approved"},
            "request_changes": {"outcome": "changes_requested", "status": "needs_changes"},
            "reject": {"outcome": "rejected", "status": "rejected"},
            "set_sensitivity": {
                "outcome": "sensitivity_updated",
                "changed": True,
                "isSensitive": kwargs["payload"].get("is_sensitive"),
                "status": "submitted",
            },
        }[kwargs["operation"]]


class FakeStorage:
    def __init__(self) -> None:
        self.signed_items: list[tuple[str, object]] = []

    def create_signed_read_urls(self, items):
        for path, stripped_at in items:
            assert stripped_at, "unstripped media must never be signed"
            self.signed_items.append((path, stripped_at))
        return {path: f"https://signed.example/{path}?token=t" for path, _ in items}


def _verifier(token: str) -> Session | None:
    accounts = {
        "reviewer": REVIEWER,
        "reviewer2": REVIEWER2,
        "admin": ADMIN,
        "unconsented": UNCONSENTED_REVIEWER,
        "author": AUTHOR,
    }
    account = accounts.get(token)
    return Session(access_token=token, account_uuid=account) if account else None


def _make_app():
    db, storage = FakeDatabase(), FakeStorage()
    app = create_app(Settings(), verifier=_verifier, db=db, storage=storage)
    return app.test_client(), db, storage


def _auth(token: str = "reviewer") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _op_code(response) -> str:
    return response.get_json()["feedback"]["opCode"]


QUEUE_KEYS = {
    "id",
    "status",
    "taxon",
    "claimedName",
    "claimedScientificName",
    "wildlifeCategory",
    "observedOn",
    "observedAt",
    "submittedAt",
    "exactLocation",
    "locationAccuracyM",
    "isSensitive",
    "contributorName",
    "isClaimed",
    "claimedByMe",
    "isOwn",
    "thumbnailUrl",
}
DETAIL_KEYS = QUEUE_KEYS | {
    "description",
    "habitatNotes",
    "behaviorNotes",
    "statusChangedAt",
    "photoUrls",
    "aiAnalysis",
    "reviewHistory",
}
# Account ids and emails must never appear in Reviewer responses.
PRIVATE_VALUES = (AUTHOR, AUTHOR2, REVIEWER2, ADMIN, "@", "createdBy", "claimedBy\"")
PRIVATE_KEYS = {
    "createdBy", "claimedBy", "contributorId", "contributor_id",
    "accountUuid", "account_uuid", "authUserId", "auth_user_id",
    "email", "emailAddress", "email_address", "userId", "user_id",
    "contributorHistory", "contributor_history",
}


def _assert_no_private_values(response) -> None:
    text = response.get_data(as_text=True)
    for value in PRIVATE_VALUES:
        assert value not in text, value

    def visit(value: object) -> None:
        if isinstance(value, dict):
            forbidden = PRIVATE_KEYS & set(value)
            assert not forbidden, forbidden
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(response.get_json())


# ---- GET /v1/review/queue ------------------------------------------------------


def test_queue_lists_pending_and_claimed_oldest_first_excluding_own_and_closed():
    client, _, storage = _make_app()

    response = client.get("/v1/review/queue", headers=_auth())

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.REVIEW_QUEUE_LISTED.value
    items = response.get_json()["data"]
    assert [item["id"] for item in items] == [OBS_OLD, OBS_CLAIMED, OBS_NEW]
    assert all(set(item) == QUEUE_KEYS for item in items)
    old, claimed, new = items
    assert old["status"] == "pending" and claimed["status"] == "claimed"
    assert old["contributorName"] == "Ana" and new["contributorName"] == "Ben"
    assert old["exactLocation"] == {"latitude": 10.7, "longitude": 124.8}
    assert claimed["isClaimed"] is True and claimed["claimedByMe"] is False
    assert claimed["taxon"]["commonName"] == "Common Kingfisher"
    assert old["isOwn"] is False
    # Only the first stripped photo is signed for the thumbnail.
    assert old["thumbnailUrl"].endswith("observations/50000000-0000-4000-8000-000000000001?token=t")
    assert new["thumbnailUrl"] is None
    assert [path for path, _ in storage.signed_items] == [
        "observations/50000000-0000-4000-8000-000000000001"
    ]
    _assert_no_private_values(response)


def test_queue_marks_the_callers_own_claim():
    client, _, _ = _make_app()

    items = client.get("/v1/review/queue?status=claimed", headers=_auth("reviewer2")).get_json()["data"]

    assert [item["id"] for item in items] == [OBS_CLAIMED]
    assert items[0]["claimedByMe"] is True


@pytest.mark.parametrize(
    "query",
    ["status=approved", "status=submitted", "status=", "limit=101", "limit=0", "offset=-1"],
)
def test_queue_rejects_invalid_query_parameters(query):
    client, _, _ = _make_app()

    response = client.get(f"/v1/review/queue?{query}", headers=_auth())

    assert response.status_code == 400


def test_queue_paginates():
    client, _, _ = _make_app()

    items = client.get("/v1/review/queue?limit=1&offset=1", headers=_auth()).get_json()["data"]

    assert [item["id"] for item in items] == [OBS_CLAIMED]


def test_queue_is_for_reviewers_and_administrators_only():
    client, _, _ = _make_app()

    assert client.get("/v1/review/queue").status_code == 401
    contributor = client.get("/v1/review/queue", headers=_auth("author"))
    assert contributor.status_code == 403
    assert _op_code(contributor) == OperationCode.FORBIDDEN.value
    assert client.get("/v1/review/queue", headers=_auth("admin")).status_code == 200
    # Reading needs no current Consent; only writes do.
    assert client.get("/v1/review/queue", headers=_auth("unconsented")).status_code == 200


# ---- GET /v1/review/observations/{uuid} -----------------------------------------


def test_detail_returns_exact_location_stripped_photos_ai_and_history():
    client, _, storage = _make_app()

    response = client.get(f"/v1/review/observations/{OBS_OLD}", headers=_auth())

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.OBSERVATION_OK.value
    data = response.get_json()["data"]
    assert set(data) == DETAIL_KEYS
    assert data["exactLocation"] == {"latitude": 10.7, "longitude": 124.8}
    assert data["description"] == "Near the river"
    assert len(data["photoUrls"]) == 2  # the unstripped photo is never signed
    assert {path for path, _ in storage.signed_items} == {
        "observations/50000000-0000-4000-8000-000000000001",
        "observations/50000000-0000-4000-8000-000000000002",
    }
    assert data["aiAnalysis"]["suggestions"][0]["commonName"] == "Common Kingfisher"
    assert "not verified" in data["aiAnalysis"]["disclaimer"].lower()
    history = data["reviewHistory"]
    assert [event["action"] for event in history] == ["claim", "unclaim"]
    assert [event["byMe"] for event in history] == [True, False]
    assert history[0]["newStatus"] == "claimed"
    _assert_no_private_values(response)


def test_detail_shows_anonymous_contributor_after_erasure():
    client, _, _ = _make_app()

    data = client.get(f"/v1/review/observations/{OBS_ERASED}", headers=_auth()).get_json()["data"]

    assert data["contributorName"] == "Anonymous Contributor"
    assert data["aiAnalysis"] is None
    assert data["photoUrls"] == [] and data["reviewHistory"] == []


@pytest.mark.parametrize("uuid", [MISSING, OBS_ARCHIVED, "not-a-uuid"])
def test_detail_for_missing_archived_or_malformed_ids_is_404(uuid):
    client, _, _ = _make_app()

    response = client.get(f"/v1/review/observations/{uuid}", headers=_auth())

    assert response.status_code == 404
    assert _op_code(response) == OperationCode.NOT_FOUND.value


def test_detail_is_for_reviewers_only():
    client, _, _ = _make_app()

    response = client.get(f"/v1/review/observations/{OBS_OLD}", headers=_auth("author"))

    assert response.status_code == 403


# ---- Writes -----------------------------------------------------------------------

WRITES = [
    # (method, path suffix, body, operation, payload sent to the database, op code)
    ("post", "claim", None, "claim", {}, OperationCode.OBSERVATION_CLAIMED),
    ("post", "unclaim", {}, "unclaim", {}, OperationCode.OBSERVATION_UNCLAIMED),
    ("post", "approve", None, "approve", {}, OperationCode.OBSERVATION_APPROVED),
    (
        "post",
        "approve",
        {"taxonId": TAXON.upper()},
        "approve",
        {"taxon_uuid": TAXON},
        OperationCode.OBSERVATION_APPROVED,
    ),
    (
        "post",
        "request-changes",
        {"reason": "  Add a clearer photo.  ", "taxonId": TAXON},
        "request_changes",
        {"reason": "Add a clearer photo.", "taxon_uuid": TAXON},
        OperationCode.OBSERVATION_CHANGES_REQUESTED,
    ),
    (
        "post",
        "reject",
        {"reason": "Not a wildlife photo."},
        "reject",
        {"reason": "Not a wildlife photo."},
        OperationCode.OBSERVATION_REJECTED,
    ),
    (
        "put",
        "sensitivity",
        {"isSensitive": True},
        "set_sensitivity",
        {"is_sensitive": True},
        OperationCode.OBSERVATION_SENSITIVITY_UPDATED,
    ),
]


def _write(client, method, suffix, body=None, *, token="reviewer", uuid=OBS_OLD):
    kwargs: dict[str, Any] = {"headers": _auth(token) if token else {}}
    if body is not None:
        kwargs["data"] = json.dumps(body)
        kwargs["content_type"] = "application/json"
    return getattr(client, method)(f"/v1/review/observations/{uuid}/{suffix}", **kwargs)


@pytest.mark.parametrize(("method", "suffix", "body", "operation", "payload", "op_code"), WRITES)
def test_writes_call_the_database_function_with_exact_arguments(method, suffix, body, operation, payload, op_code):
    client, db, _ = _make_app()

    response = _write(client, method, suffix, body, uuid=OBS_OLD.upper())

    assert response.status_code == 200
    assert _op_code(response) == op_code.value
    assert db.review_calls == [
        {
            "operation": operation,
            "actor": REVIEWER,
            "observation_uuid": OBS_OLD,
            "payload": payload,
        }
    ]


@pytest.mark.parametrize(
    ("suffix", "body", "status"),
    [
        ("claim", None, "claimed"),
        ("unclaim", None, "pending"),
        ("approve", {"taxonId": TAXON}, "approved"),
        ("request-changes", {"reason": "More photos."}, "needs_changes"),
        ("reject", {"reason": "Duplicate."}, "rejected"),
    ],
)
def test_write_responses_use_the_api_status_vocabulary(suffix, body, status):
    client, _, _ = _make_app()

    response = _write(client, "post", suffix, body)

    assert response.get_json()["data"] == {"id": OBS_OLD, "status": status}


def test_sensitivity_returns_the_real_resulting_value():
    client, db, _ = _make_app()
    # The Taxon is sensitive by default, so an unflag keeps it sensitive.
    db.review_result = {
        "outcome": "sensitivity_updated",
        "changed": False,
        "isSensitive": True,
        "status": "approved",
    }

    response = _write(client, "put", "sensitivity", {"isSensitive": False})

    assert response.status_code == 200
    assert response.get_json()["data"] == {"id": OBS_OLD, "status": "approved", "isSensitive": True}
    assert db.review_calls[0]["payload"] == {"is_sensitive": False}


@pytest.mark.parametrize(
    ("outcome", "status", "op_code"),
    [
        ("forbidden", 403, OperationCode.FORBIDDEN),
        ("not_found", 404, OperationCode.NOT_FOUND),
        ("self_claim", 403, OperationCode.SELF_CLAIM_NOT_ALLOWED),
        ("already_claimed", 409, OperationCode.ALREADY_CLAIMED),
        ("claim_required", 409, OperationCode.CLAIM_REQUIRED),
        ("invalid_status", 409, OperationCode.INVALID_STATUS_TRANSITION),
        ("reason_required", 400, OperationCode.REASON_REQUIRED),
        ("taxon_required", 400, OperationCode.TAXON_REQUIRED),
        ("taxon_not_found", 400, OperationCode.VALIDATION_ERROR),
        ("approved", 503, OperationCode.DATABASE_UNAVAILABLE),  # wrong outcome for a claim
        ("surprise", 503, OperationCode.DATABASE_UNAVAILABLE),
    ],
)
def test_database_outcomes_map_to_api_errors(outcome, status, op_code):
    client, db, _ = _make_app()
    db.review_result = {"outcome": outcome}

    response = _write(client, "post", "claim")

    assert response.status_code == status
    assert _op_code(response) == op_code.value
    assert response.get_json()["data"] is None


def test_success_with_an_unknown_status_is_an_outage():
    client, db, _ = _make_app()
    db.review_result = {"outcome": "claimed", "status": "teleported"}

    response = _write(client, "post", "claim")

    assert response.status_code == 503


def test_database_consent_refusal_is_a_403():
    client, db, _ = _make_app()
    db.review_error = ConsentRejectedByDatabaseError("refused")

    response = _write(client, "post", "claim")

    assert response.status_code == 403
    assert _op_code(response) == OperationCode.CONSENT_REQUIRED.value


@pytest.mark.parametrize(
    ("suffix", "body", "op_code"),
    [
        ("request-changes", {}, OperationCode.REASON_REQUIRED),
        ("request-changes", None, OperationCode.REASON_REQUIRED),
        ("request-changes", {"reason": "   "}, OperationCode.REASON_REQUIRED),
        ("reject", {"reason": None}, OperationCode.REASON_REQUIRED),
        ("reject", {"reason": "x" * 1001}, OperationCode.VALIDATION_ERROR),
        ("reject", {"reason": 42}, OperationCode.VALIDATION_ERROR),
        ("reject", {"reason": "line one\nline two"}, OperationCode.VALIDATION_ERROR),
        ("reject", {"reason": "bell\x07"}, OperationCode.VALIDATION_ERROR),
        ("reject", {"reason": "ok", "taxonId": TAXON}, OperationCode.VALIDATION_ERROR),
        ("approve", {"taxonId": "not-a-uuid"}, OperationCode.VALIDATION_ERROR),
        ("approve", {"taxonId": 7}, OperationCode.VALIDATION_ERROR),
        ("approve", {"status": "approved"}, OperationCode.VALIDATION_ERROR),
        ("approve", ["taxonId"], OperationCode.VALIDATION_ERROR),
        ("claim", {"claimedBy": REVIEWER2}, OperationCode.VALIDATION_ERROR),
        ("unclaim", {"force": True}, OperationCode.VALIDATION_ERROR),
    ],
)
def test_invalid_bodies_are_refused_before_the_database(suffix, body, op_code):
    client, db, _ = _make_app()

    response = _write(client, "post", suffix, body)

    assert response.status_code == 400
    assert _op_code(response) == op_code.value
    assert db.review_calls == []


def test_reason_of_exactly_1000_characters_is_accepted():
    client, db, _ = _make_app()

    response = _write(client, "post", "reject", {"reason": "x" * 1000})

    assert response.status_code == 200
    assert len(db.review_calls[0]["payload"]["reason"]) == 1000


@pytest.mark.parametrize("body", [None, {}, {"isSensitive": "true"}, {"isSensitive": 1}, {"isSensitive": True, "x": 1}])
def test_sensitivity_requires_a_boolean(body):
    client, db, _ = _make_app()

    response = _write(client, "put", "sensitivity", body)

    assert response.status_code == 400
    assert db.review_calls == []


@pytest.mark.parametrize(("method", "suffix", "body", "operation", "payload", "op_code"), WRITES)
def test_writes_require_a_reviewer_session_and_current_consent(method, suffix, body, operation, payload, op_code):
    client, db, _ = _make_app()

    assert _write(client, method, suffix, body, token=None).status_code == 401
    contributor = _write(client, method, suffix, body, token="author")
    assert contributor.status_code == 403
    assert _op_code(contributor) == OperationCode.FORBIDDEN.value
    unconsented = _write(client, method, suffix, body, token="unconsented")
    assert unconsented.status_code == 403
    assert _op_code(unconsented) == OperationCode.CONSENT_REQUIRED.value
    assert db.review_calls == []


def test_administrators_can_write():
    client, db, _ = _make_app()

    response = _write(client, "post", "unclaim", token="admin", uuid=OBS_CLAIMED)

    assert response.status_code == 200
    assert db.review_calls[0]["actor"] == ADMIN


def test_malformed_ids_on_writes_are_404_without_calling_the_database():
    client, db, _ = _make_app()

    response = _write(client, "post", "claim", uuid="not-a-uuid")

    assert response.status_code == 404
    assert db.review_calls == []


def test_sensitivity_route_accepts_only_put():
    client, _, _ = _make_app()

    response = _write(client, "post", "sensitivity", {"isSensitive": True})

    assert response.status_code == 405


def test_claim_competition_needs_changes_and_contributor_resubmission_api_flow():
    """Exercise API orchestration with a stateful RPC-contract fake.

    The fake models persistence between requests; this verifies route/service
    integration, not the PostgreSQL function implementation.
    """

    class StatefulDatabase(FakeDatabase):
        def __init__(self):
            super().__init__()
            self.contributor_calls: list[dict[str, Any]] = []

        def apply_review_action(self, **kwargs):
            self.review_calls.append(kwargs)
            row = next(
                row for row in self.tables["observation"]
                if row["uuid"] == kwargs["observation_uuid"]
            )
            operation = kwargs["operation"]
            actor = kwargs["actor"]
            if operation == "claim":
                if row["createdBy"] == actor:
                    return {"outcome": "self_claim"}
                if row["status"] == "claimed":
                    return {"outcome": "already_claimed"}
                if row["status"] != "pending":
                    return {"outcome": "invalid_status"}
                row["status"] = "claimed"
                row["claimedBy"] = actor
                return {"outcome": "claimed", "status": "under_review"}

            if row["status"] != "claimed" or row["claimedBy"] != actor:
                return {"outcome": "claim_required"}
            if operation == "request_changes":
                row["status"] = "needs_changes"
                row["claimedBy"] = None
                self.tables["review_event"].append(
                    {
                        "observationUuid": row["uuid"],
                        "action": "request_changes",
                        "reason": kwargs["payload"]["reason"],
                        "corrections": None,
                        "previousStatus": "claimed",
                        "newStatus": "needs_changes",
                        "createdBy": actor,
                        "createdAt": "2026-12-07T00:00:00+00:00",
                    }
                )
                return {"outcome": "changes_requested", "status": "needs_changes"}
            raise AssertionError(f"unexpected transition in test: {operation}")

        def apply_contributor_observation_action(self, **kwargs):
            self.contributor_calls.append(kwargs)
            row = next(
                row for row in self.tables["observation"]
                if row["uuid"] == kwargs["observation_uuid"]
            )
            if row["createdBy"] != kwargs["actor"]:
                return {"outcome": "not_found"}
            if row["status"] != "needs_changes":
                return {"outcome": "invalid_status"}
            row.update(kwargs["payload"])
            row["isSensitive"] = kwargs["payload"].get("is_sensitive", row["isSensitive"])
            row["status"] = "pending"
            return {"outcome": "updated", "removedStoragePaths": []}

    db = StatefulDatabase()

    def verifier(token: str) -> Session | None:
        accounts = {"reviewer": REVIEWER, "reviewer2": REVIEWER2, "author": AUTHOR, "author2": AUTHOR2}
        account = accounts.get(token)
        return Session(access_token=token, account_uuid=account) if account else None

    client = create_app(
        Settings(), verifier=verifier, db=db, storage=FakeStorage()
    ).test_client()

    claim = client.post(f"/v1/review/observations/{OBS_OLD}/claim", headers=_auth())
    assert claim.status_code == 200
    assert claim.get_json()["data"] == {"id": OBS_OLD, "status": "claimed"}
    assert db.tables["observation"][[r["uuid"] for r in db.tables["observation"]].index(OBS_OLD)]["claimedBy"] == REVIEWER

    competing_claim = client.post(
        f"/v1/review/observations/{OBS_OLD}/claim", headers=_auth("reviewer2")
    )
    assert competing_claim.status_code == 409
    assert competing_claim.get_json()["data"] is None
    assert competing_claim.get_json()["feedback"]["opCode"] == OperationCode.ALREADY_CLAIMED.value

    wrong_reviewer_decision = client.post(
        f"/v1/review/observations/{OBS_OLD}/request-changes",
        json={"reason": "Add context"},
        headers=_auth("reviewer2"),
    )
    assert wrong_reviewer_decision.status_code == 409
    assert wrong_reviewer_decision.get_json()["feedback"]["opCode"] == OperationCode.CLAIM_REQUIRED.value

    requested = client.post(
        f"/v1/review/observations/{OBS_OLD}/request-changes",
        json={"reason": "Add context"},
        headers=_auth(),
    )
    assert requested.status_code == 200
    assert requested.get_json()["data"] == {"id": OBS_OLD, "status": "needs_changes"}

    before_update_calls = len(db.contributor_calls)
    wrong_owner = client.patch(
        f"/v1/me/observations/{OBS_OLD}",
        json={"isSensitive": True},
        headers=_auth("author2"),
    )
    assert wrong_owner.status_code == 404
    assert wrong_owner.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value
    assert len(db.contributor_calls) == before_update_calls

    resubmitted = client.patch(
        f"/v1/me/observations/{OBS_OLD}",
        json={"isSensitive": True},
        headers=_auth("author"),
    )
    assert resubmitted.status_code == 200
    assert resubmitted.get_json()["data"]["status"] == "pending"
    assert resubmitted.get_json()["data"]["isSensitive"] is True
    assert db.contributor_calls[-1]["actor"] == AUTHOR
    assert db.contributor_calls[-1]["observation_uuid"] == OBS_OLD

    detail = client.get(f"/v1/review/observations/{OBS_OLD}", headers=_auth())
    assert detail.status_code == 200
    assert detail.get_json()["data"]["status"] == "pending"
    assert any(
        event["action"] == "request_changes" and event["reason"] == "Add context"
        for event in detail.get_json()["data"]["reviewHistory"]
    )
