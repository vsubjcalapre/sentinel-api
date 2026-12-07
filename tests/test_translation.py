from __future__ import annotations

import pytest

from sentinel_api.translation import (
    UnexpectedDatabaseEnumError,
    camel_to_snake,
    column_to_db,
    filter_value_to_db,
    report_count_row_to_api,
    row_to_api,
    row_to_db,
    snake_to_camel,
)


@pytest.mark.parametrize(
    ("snake", "camel"),
    [
        ("uuid", "uuid"),
        ("created_by", "createdBy"),
        ("public_attribution_enabled", "publicAttributionEnabled"),
        ("location_accuracy_m", "locationAccuracyM"),
        ("exif_stripped_at", "exifStrippedAt"),
    ],
)
def test_snake_and_camel_case_round_trip(snake, camel):
    assert snake_to_camel(snake) == camel
    assert camel_to_snake(camel) == snake


def test_observation_row_translates_keys_and_enums_both_directions():
    db_row = {
        "uuid": "obs-1",
        "wildlife_category": "bird",
        "status": "submitted",
        "claimed_common_name": "Philippine Eagle",
        "exact_location": "0101000020E6100000...",
        "public_location": "0101000020E6100000...",
        "is_sensitive": True,
        "created_by": "acct-1",
    }

    api_row = row_to_api("observation", db_row)

    assert api_row == {
        "uuid": "obs-1",
        "wildlifeCategory": "bird",
        "status": "pending",
        "claimedCommonName": "Philippine Eagle",
        "exactLocation": "0101000020E6100000...",
        "publicLocation": "0101000020E6100000...",
        "isSensitive": True,
        "createdBy": "acct-1",
    }
    assert row_to_db("observation", api_row) == db_row


@pytest.mark.parametrize(
    ("db_status", "api_status"),
    [
        ("submitted", "pending"),
        ("under_review", "claimed"),
        ("needs_changes", "needs_changes"),
        ("approved", "approved"),
        ("rejected", "rejected"),
        ("withdrawn", "withdrawn"),
    ],
)
def test_observation_status_translations(db_status, api_status):
    assert row_to_api("observation", {"status": db_status}) == {"status": api_status}
    assert row_to_db("observation", {"status": api_status}) == {"status": db_status}


@pytest.mark.parametrize(
    ("db_role", "api_role"),
    [
        ("contributor", "contributor"),
        ("reviewer", "reviewer"),
        ("admin", "administrator"),
    ],
)
def test_profile_role_translations(db_role, api_role):
    assert row_to_api("profile", {"role": db_role}) == {"role": api_role}
    assert row_to_db("profile", {"role": api_role}) == {"role": db_role}


@pytest.mark.parametrize(
    "category",
    ["bird", "mammal", "reptile", "amphibian", "insect", "other"],
)
def test_wildlife_category_canonical_values(category):
    assert row_to_api("taxon", {"category": category}) == {"category": category}
    assert row_to_db("taxon", {"category": category}) == {"category": category}


def test_ai_analysis_status_is_not_confused_with_observation_status():
    db_row = {
        "uuid": "ai-1",
        "observation_uuid": "obs-1",
        "status": "pending",
        "structured_result": {"suggested_name": "Owl", "confidence_score": 0.9},
    }

    api_row = row_to_api("ai_analysis", db_row)

    assert api_row == {
        "uuid": "ai-1",
        "observationUuid": "obs-1",
        "status": "pending",
        "structuredResult": {"suggested_name": "Owl", "confidence_score": 0.9},
    }
    assert row_to_db("ai_analysis", api_row) == db_row


def test_review_event_translates_nullable_statuses_and_preserves_jsonb():
    db_row = {
        "uuid": "rev-1",
        "previous_status": "submitted",
        "new_status": "under_review",
        "corrections": {"wildlife_category": "mammal"},
    }

    api_row = row_to_api("review_event", db_row)

    assert api_row == {
        "uuid": "rev-1",
        "previousStatus": "pending",
        "newStatus": "claimed",
        "corrections": {"wildlife_category": "mammal"},
    }
    assert row_to_api("review_event", {"previous_status": None}) == {
        "previousStatus": None
    }


def test_invalid_api_enum_raises_value_error_on_write():
    with pytest.raises(ValueError, match="wildlife_category"):
        row_to_db("observation", {"wildlifeCategory": "fish"})
    with pytest.raises(ValueError, match="user_role"):
        row_to_db("profile", {"role": "admin"})
    with pytest.raises(ValueError, match="observation_status"):
        row_to_db("observation", {"status": "submitted"})


def test_unexpected_db_enum_raises_on_read():
    with pytest.raises(UnexpectedDatabaseEnumError):
        row_to_api("observation", {"status": "unknown_state"})
    with pytest.raises(UnexpectedDatabaseEnumError):
        row_to_api("profile", {"role": "superuser"})


def test_filter_value_and_column_translation():
    assert column_to_db("wildlifeCategory") == "wildlife_category"
    assert column_to_db("created_by") == "created_by"
    assert filter_value_to_db("observation", "status", "claimed") == "under_review"
    assert filter_value_to_db("observation", "status", ["pending", "claimed"]) == [
        "submitted",
        "under_review",
    ]
    assert filter_value_to_db("observation", "status", None) is None


def test_report_count_row_translates_status_bucket_and_count_key():
    assert report_count_row_to_api(
        {"dimension": "status", "bucket": "under_review", "observation_count": "12"}
    ) == {"dimension": "status", "bucket": "claimed", "observationCount": "12"}
    assert report_count_row_to_api(
        {"dimension": "category", "bucket": "bird", "observation_count": "<5"}
    ) == {"dimension": "category", "bucket": "bird", "observationCount": "<5"}
    assert report_count_row_to_api(
        {"dimension": "total", "bucket": "contributors", "observation_count": "42"}
    ) == {"dimension": "total", "bucket": "contributors", "observationCount": "42"}
