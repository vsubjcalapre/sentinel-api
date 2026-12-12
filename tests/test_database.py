from __future__ import annotations

import json
from datetime import date, datetime

import httpx
import pytest

from sentinel_api.config import Settings
from sentinel_api.database import (
    MAX_BATCH_SIZE,
    MAX_PAGE_SIZE,
    ConsentRejectedByDatabaseError,
    DatabaseError,
    OwnershipConflictError,
    QueryFilter,
    SupabaseDatabase,
)

TEST_SETTINGS = Settings(
    supabase_url="https://sentinel.supabase.co",
    supabase_service_role_key="sb_secret_test",
)


def make_db(handler, *, timeout: float = 3.0) -> SupabaseDatabase:
    return SupabaseDatabase(
        settings=TEST_SETTINGS,
        transport=httpx.MockTransport(handler),
        timeout=timeout,
    )


def test_list_page_applies_filters_projection_ordering_and_translation():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "uuid": "obs-1",
                    "status": "under_review",
                    "wildlife_category": "bird",
                    "submitted_at": "2026-12-01T00:00:00Z",
                }
            ],
            request=request,
        )

    db = make_db(handler)
    rows = db.list_page(
        "observation",
        filters=[
            QueryFilter("status", "in", ["pending", "claimed"]),
            QueryFilter("archivedAt", "is", None),
            QueryFilter("observedAt", "gte", "2026-11-01T00:00:00Z"),
        ],
        columns=["uuid", "status", "wildlifeCategory", "submittedAt"],
        order_by="submittedAt",
        descending=True,
        offset=20,
        limit=10,
    )

    assert rows == [
        {
            "uuid": "obs-1",
            "status": "claimed",
            "wildlifeCategory": "bird",
            "submittedAt": "2026-12-01T00:00:00Z",
        }
    ]
    assert len(seen) == 1
    req = seen[0]
    assert req.headers["authorization"] == "Bearer sb_secret_test"
    assert req.headers["apikey"] == "sb_secret_test"
    url = str(req.url)
    assert "select=uuid%2Cstatus%2Cwildlife_category%2Csubmitted_at" in url
    assert "status=in.%28submitted%2Cunder_review%29" in url
    assert "archived_at=is.null" in url
    assert "observed_at=gte.2026-11-01T00%3A00%3A00Z" in url
    assert "order=submitted_at.desc" in url
    assert "offset=20" in url
    assert "limit=10" in url


def test_get_by_uuid_returns_translated_row_or_none():
    def found_handler(request: httpx.Request) -> httpx.Response:
        assert "uuid=eq.profile-1" in str(request.url)
        return httpx.Response(
            200,
            json=[{"uuid": "profile-1", "display_name": "Ana", "role": "admin"}],
            request=request,
        )

    assert make_db(found_handler).get_by_uuid("profile", "profile-1") == {
        "uuid": "profile-1",
        "displayName": "Ana",
        "role": "administrator",
    }

    def missing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[], request=request)

    assert make_db(missing_handler).get_by_uuid("profile", "missing") is None


def test_insert_and_update_translate_payloads_and_responses():
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        seen.append((request.method, str(request.url), body))
        if request.method == "POST":
            return httpx.Response(
                201,
                json=[{"uuid": "obs-1", "status": "submitted", "wildlife_category": "mammal"}],
                request=request,
            )
        return httpx.Response(
            200,
            json=[{"uuid": "obs-1", "status": "under_review", "claimed_by": "rev-1"}],
            request=request,
        )

    db = make_db(handler)
    inserted = db.insert(
        "observation",
        {"uuid": "obs-1", "status": "pending", "wildlifeCategory": "mammal"},
    )
    updated = db.update(
        "observation",
        {"status": "claimed", "claimedBy": "rev-1"},
        filters={"uuid": "obs-1", "status": "pending"},
    )

    assert inserted == {"uuid": "obs-1", "status": "pending", "wildlifeCategory": "mammal"}
    assert updated == [{"uuid": "obs-1", "status": "claimed", "claimedBy": "rev-1"}]
    assert seen[0][0] == "POST"
    assert seen[0][2] == {"uuid": "obs-1", "status": "submitted", "wildlife_category": "mammal"}
    assert seen[1][0] == "PATCH"
    assert "uuid=eq.obs-1" in seen[1][1]
    assert "status=eq.submitted" in seen[1][1]
    assert seen[1][2] == {"status": "under_review", "claimed_by": "rev-1"}


def test_update_requires_non_empty_values_and_filters():
    db = make_db(lambda req: httpx.Response(200, json=[], request=req))
    with pytest.raises(ValueError, match="values"):
        db.update("observation", {}, filters={"uuid": "obs-1"})
    with pytest.raises(ValueError, match="filters"):
        db.update("observation", {"status": "claimed"}, filters={})


def test_upsert_batch_prechecks_ownership_and_uses_single_postgrest_merge_upsert():
    seen: list[tuple[str, str, dict[str, str], object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        seen.append((request.method, str(request.url), dict(request.headers), body))
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[{"uuid": "obs-existing", "created_by": "acct-1"}],
                request=request,
            )
        if request.method == "POST":
            return httpx.Response(
                201,
                json=[
                    {
                        "uuid": "obs-new",
                        "status": "submitted",
                        "wildlife_category": "bird",
                        "created_by": "acct-1",
                    },
                    {
                        "uuid": "obs-existing",
                        "status": "submitted",
                        "wildlife_category": "insect",
                        "created_by": "acct-1",
                    },
                ],
                request=request,
            )
        raise AssertionError(f"unexpected {request.method}")

    db = make_db(handler)
    result = db.upsert_batch(
        "observation",
        [
            {"uuid": "obs-existing", "status": "pending", "wildlifeCategory": "insect"},
            {"uuid": "obs-new", "status": "pending", "wildlifeCategory": "bird"},
            {"uuid": "obs-new", "status": "pending", "wildlifeCategory": "bird"},
        ],
        account_uuid="acct-1",
    )

    assert result == [
        {
            "uuid": "obs-existing",
            "status": "pending",
            "wildlifeCategory": "insect",
            "createdBy": "acct-1",
        },
        {
            "uuid": "obs-new",
            "status": "pending",
            "wildlifeCategory": "bird",
            "createdBy": "acct-1",
        },
    ]
    assert [entry[0] for entry in seen] == ["GET", "POST"]
    assert "on_conflict=uuid" in seen[1][1]
    assert "resolution=merge-duplicates" in seen[1][2].get("prefer", "")
    assert seen[1][3] == [
        {
            "uuid": "obs-existing",
            "status": "submitted",
            "wildlife_category": "insect",
            "created_by": "acct-1",
        },
        {
            "uuid": "obs-new",
            "status": "submitted",
            "wildlife_category": "bird",
            "created_by": "acct-1",
        },
    ]


def test_ownership_conflict_error_is_not_a_database_error():
    assert not issubclass(OwnershipConflictError, DatabaseError)


@pytest.mark.parametrize("existing_owner", ["other-account", None])
def test_upsert_batch_raises_ownership_conflict_for_other_or_anonymized_rows(
    existing_owner,
):
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(
            200,
            json=[{"uuid": "obs-1", "created_by": existing_owner}],
            request=request,
        )

    db = make_db(handler)
    with pytest.raises(OwnershipConflictError):
        db.upsert_batch(
            "observation",
            [{"uuid": "obs-1", "status": "pending", "wildlifeCategory": "bird"}],
            account_uuid="acct-1",
        )
    assert methods == ["GET"]


def test_upsert_batch_rejects_conflicting_client_created_by_and_duplicate_uuids():
    db = make_db(lambda req: httpx.Response(200, json=[], request=req))

    with pytest.raises(ValueError, match="createdBy"):
        db.upsert_batch(
            "observation",
            [{"uuid": "obs-1", "createdBy": "spoofed-acct"}],
            account_uuid="acct-1",
        )

    with pytest.raises(ValueError, match="conflicting"):
        db.upsert_batch(
            "observation",
            [
                {"uuid": "obs-1", "description": "first"},
                {"uuid": "obs-1", "description": "second"},
            ],
            account_uuid="acct-1",
        )


def test_all_six_database_rpcs_work_and_translate():
    seen: list[tuple[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else {}
        seen.append((request.url.path, body))
        if request.url.path.endswith("/rpc/current_privacy_notice_uuid"):
            return httpx.Response(200, json="notice-uuid-1", request=request)
        if request.url.path.endswith("/rpc/has_current_consent"):
            return httpx.Response(200, json=True, request=request)
        if request.url.path.endswith("/rpc/report_observation_counts"):
            return httpx.Response(
                200,
                json=[
                    {"dimension": "status", "bucket": "submitted", "observation_count": "7"},
                    {"dimension": "status", "bucket": "under_review", "observation_count": "<5"},
                    {"dimension": "category", "bucket": "bird", "observation_count": "12"},
                    {"dimension": "total", "bucket": "contributors", "observation_count": "9"},
                ],
                request=request,
            )
        if request.url.path.endswith("/rpc/run_retention_purge"):
            return httpx.Response(
                200,
                json=[
                    {"storage_path": "observations/media-1"},
                    {"storage_path": "observations/media-2"},
                ],
                request=request,
            )
        if request.url.path.endswith("/rpc/erase_contributor"):
            return httpx.Response(
                200,
                json=[{"storage_path": "observations/unapproved-1"}],
                request=request,
            )
        if request.url.path.endswith("/rpc/apply_contributor_observation_action"):
            return httpx.Response(200, json={"outcome": "created"}, request=request)
        raise AssertionError(f"unexpected path {request.url.path}")

    db = make_db(handler)

    assert db.current_privacy_notice_uuid() == "notice-uuid-1"
    assert db.has_current_consent("acct-1") is True
    assert db.report_observation_counts(date(2026, 11, 1), date(2026, 11, 30)) == [
        {"dimension": "status", "bucket": "pending", "observationCount": "7"},
        {"dimension": "status", "bucket": "claimed", "observationCount": "<5"},
        {"dimension": "category", "bucket": "bird", "observationCount": "12"},
        {"dimension": "total", "bucket": "contributors", "observationCount": "9"},
    ]
    assert db.run_retention_purge() == ["observations/media-1", "observations/media-2"]
    assert db.erase_contributor("acct-1") == ["observations/unapproved-1"]
    assert db.apply_contributor_observation_action(
        operation="submit",
        actor="acct-1",
        observation_uuid="obs-1",
        payload={"wildlife_category": "bird"},
        media_uuids=["media-1"],
    ) == {"outcome": "created"}

    assert seen == [
        ("/rest/v1/rpc/current_privacy_notice_uuid", {}),
        ("/rest/v1/rpc/has_current_consent", {"p_account": "acct-1"}),
        (
            "/rest/v1/rpc/report_observation_counts",
            {"p_from": "2026-11-01", "p_to": "2026-11-30"},
        ),
        ("/rest/v1/rpc/run_retention_purge", {}),
        ("/rest/v1/rpc/erase_contributor", {"p_account": "acct-1"}),
        (
            "/rest/v1/rpc/apply_contributor_observation_action",
            {
                "p_operation": "submit",
                "p_actor": "acct-1",
                "p_observation_uuid": "obs-1",
                "p_payload": {"wildlife_category": "bird"},
                "p_media_uuids": ["media-1"],
            },
        ),
    ]


@pytest.mark.parametrize(
    ("offset", "limit"),
    [(-1, 10), (0, 0), (0, MAX_PAGE_SIZE + 1)],
)
def test_list_page_rejects_unbounded_ranges(offset, limit):
    db = make_db(lambda req: httpx.Response(200, json=[], request=req))
    with pytest.raises(ValueError):
        db.list_page("observation", offset=offset, limit=limit)


def test_batch_size_limit_is_enforced():
    db = make_db(lambda req: httpx.Response(200, json=[], request=req))
    rows = [{"uuid": f"row-{index}"} for index in range(MAX_BATCH_SIZE + 1)]
    with pytest.raises(ValueError):
        db.upsert_batch("observation", rows, account_uuid="acct-1")


@pytest.mark.parametrize("timeout", [0.0, -1.0, 10.0])
def test_database_rejects_out_of_bounds_timeout(timeout):
    with pytest.raises(ValueError, match="timeout"):
        make_db(lambda req: httpx.Response(200, json=[], request=req), timeout=timeout)


def test_database_errors_wrap_upstream_text_and_unexpected_enums():
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            json={"message": "secret postgres detail: relation foo"},
            request=request,
        )

    with pytest.raises(DatabaseError) as err:
        make_db(fail_handler).list_page("observation")
    assert "secret postgres detail" not in str(err.value)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("internal socket timeout detail", request=request)

    with pytest.raises(DatabaseError) as timeout_err:
        make_db(timeout_handler).has_current_consent("acct-1")
    assert "internal socket timeout detail" not in str(timeout_err.value)

    def bad_enum_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[{"uuid": "obs-1", "status": "mystery_db_enum"}],
            request=request,
        )

    with pytest.raises(DatabaseError) as enum_err:
        make_db(bad_enum_handler).list_page("observation")
    assert "mystery_db_enum" not in str(enum_err.value)


def test_invalid_is_filter_and_datetime_report_args_raise_value_error():
    db = make_db(lambda req: httpx.Response(200, json=[], request=req))

    with pytest.raises(ValueError, match="is"):
        db.list_page("observation", filters=[QueryFilter("archivedAt", "is", "not-null")])

    with pytest.raises(ValueError, match="date_from"):
        db.report_observation_counts(datetime(2026, 11, 1, 12, 0), date(2026, 11, 30))


def test_upsert_merges_single_row_on_conflict_columns_without_created_by():
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        seen.append((request.method, str(request.url), body))
        return httpx.Response(
            200,
            json=[
                {
                    "uuid": "ai-1",
                    "observation_uuid": "obs-1",
                    "analysis_type": "species_suggestion",
                    "status": "completed",
                    "provider": "gemini",
                    "model": "gemini-2.5-flash",
                    "structured_result": {"disclaimer": "AI-assisted suggestion — not verified", "suggestions": []},
                    "started_at": "2026-12-07T00:00:00+00:00",
                    "error_message": None,
                    "updated_at": "2026-12-07T00:00:01+00:00",
                }
            ],
            request=request,
        )

    db = make_db(handler)
    persisted = db.upsert(
        "ai_analysis",
        {
            "observationUuid": "obs-1",
            "analysisType": "species_suggestion",
            "status": "completed",
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "structuredResult": {"disclaimer": "AI-assisted suggestion — not verified", "suggestions": []},
            "startedAt": "2026-12-07T00:00:00+00:00",
            "errorMessage": None,
        },
        on_conflict=("observationUuid", "analysisType"),
    )

    assert persisted["uuid"] == "ai-1"
    assert persisted["observationUuid"] == "obs-1"
    assert persisted["analysisType"] == "species_suggestion"
    assert persisted["status"] == "completed"
    assert len(seen) == 1
    method, url, body = seen[0]
    assert method == "POST"
    assert "on_conflict=observation_uuid%2Canalysis_type" in url
    assert body["observation_uuid"] == "obs-1"
    assert body["analysis_type"] == "species_suggestion"
    assert "created_by" not in body


def test_upsert_validates_inputs_and_wraps_errors():
    db = make_db(lambda req: httpx.Response(500, json={"message": "db down"}, request=req))

    with pytest.raises(ValueError, match="row"):
        db.upsert("ai_analysis", {}, on_conflict=("observationUuid", "analysisType"))
    with pytest.raises(ValueError, match="on_conflict"):
        db.upsert("ai_analysis", {"observationUuid": "obs-1"}, on_conflict=())
    with pytest.raises(DatabaseError):
        db.upsert(
            "ai_analysis",
            {"observationUuid": "obs-1", "analysisType": "species_suggestion"},
            on_conflict=("observationUuid", "analysisType"),
        )


_CONSENT_TRIGGER_ERROR = {
    "code": "42501",
    "message": "Consent to the current Privacy Notice is required",
    "details": None,
    "hint": None,
}


def _consent_trigger_handler(request: httpx.Request) -> httpx.Response:
    # upsert_batch checks ownership with a GET before it writes.
    if request.method == "GET":
        return httpx.Response(200, json=[], request=request)
    return httpx.Response(403, json=_CONSENT_TRIGGER_ERROR, request=request)


@pytest.mark.parametrize(
    "call",
    [
        lambda db: db.insert("observation", {"uuid": "obs-1"}),
        lambda db: db.upsert("observation", {"uuid": "obs-1"}, on_conflict="uuid"),
        lambda db: db.update("observation", {"description": "x"}, filters={"uuid": "obs-1"}),
        lambda db: db.upsert_batch("observation", [{"uuid": "obs-1"}], account_uuid="acct-1"),
        lambda db: db.has_current_consent("acct-1"),
    ],
    ids=["insert", "upsert", "update", "upsert_batch", "rpc"],
)
def test_consent_trigger_refusal_raises_consent_rejected_error(call):
    db = make_db(_consent_trigger_handler)

    with pytest.raises(ConsentRejectedByDatabaseError):
        call(db)


@pytest.mark.parametrize(
    "error",
    [
        {"code": "42501", "message": "permission denied for table observation"},
        {"code": "23514", "message": "Consent to the current Privacy Notice is required"},
        {"code": "PGRST301", "message": "JWT expired"},
    ],
)
def test_other_database_errors_are_not_treated_as_consent_refusals(error):
    db = make_db(lambda req: httpx.Response(403, json=error, request=req))

    with pytest.raises(DatabaseError) as raised:
        db.insert("observation", {"uuid": "obs-1"})

    assert not isinstance(raised.value, ConsentRejectedByDatabaseError)


# ---- apply_review_action (v1.0.2.sql) ---------------------------------------


def test_apply_review_action_calls_the_rpc_with_exact_parameters():
    seen: list[tuple[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={"outcome": "changes_requested", "status": "needs_changes"},
            request=request,
        )

    result = make_db(handler).apply_review_action(
        operation="request_changes",
        actor="acct-reviewer",
        observation_uuid="obs-1",
        payload={"reason": "Add a clearer photo.", "taxon_uuid": "taxon-1"},
    )

    assert result == {"outcome": "changes_requested", "status": "needs_changes"}
    assert seen == [
        (
            "/rest/v1/rpc/apply_review_action",
            {
                "p_operation": "request_changes",
                "p_actor": "acct-reviewer",
                "p_observation_uuid": "obs-1",
                "p_payload": {"reason": "Add a clearer photo.", "taxon_uuid": "taxon-1"},
            },
        )
    ]


@pytest.mark.parametrize("body", [None, [], "approved", {"status": "approved"}, {"outcome": 1}])
def test_apply_review_action_rejects_invalid_rpc_responses(body):
    db = make_db(lambda req: httpx.Response(200, json=body, request=req))

    with pytest.raises(DatabaseError):
        db.apply_review_action(
            operation="claim",
            actor="acct-reviewer",
            observation_uuid="obs-1",
            payload={},
        )


@pytest.mark.parametrize(
    ("actor", "observation_uuid"),
    [("", "obs-1"), ("acct-reviewer", ""), ("acct reviewer", "obs-1")],
)
def test_apply_review_action_validates_identifiers_before_calling(actor, observation_uuid):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with pytest.raises(ValueError):
        make_db(handler).apply_review_action(
            operation="claim",
            actor=actor,
            observation_uuid=observation_uuid,
            payload={},
        )


def test_apply_review_action_maps_the_consent_refusal_to_a_403_error():
    db = make_db(lambda req: httpx.Response(403, json=_CONSENT_TRIGGER_ERROR, request=req))

    with pytest.raises(ConsentRejectedByDatabaseError):
        db.apply_review_action(
            operation="approve",
            actor="acct-reviewer",
            observation_uuid="obs-1",
            payload={"taxon_uuid": "taxon-1"},
        )


def test_apply_review_action_surfaces_other_errors_as_outages_without_detail():
    db = make_db(
        lambda req: httpx.Response(
            400,
            json={"code": "22023", "message": "Invalid review fields", "details": None, "hint": None},
            request=req,
        )
    )

    with pytest.raises(DatabaseError) as raised:
        db.apply_review_action(
            operation="claim",
            actor="acct-reviewer",
            observation_uuid="obs-1",
            payload={"status": "approved"},
        )

    assert not isinstance(raised.value, ConsentRejectedByDatabaseError)
    assert "Invalid review fields" not in str(raised.value)
