from sentinel_api.table_registry import (
    ADMIN,
    REVIEWER,
    SIGNED_IN,
    TABLE_REGISTRY,
)


def test_registry_covers_schema_tables_and_tracks_server_only_records():
    assert set(TABLE_REGISTRY) == {
        "privacy_notice",
        "profile",
        "taxon",
        "observation",
        "observation_media",
        "ai_analysis",
        "review_event",
        "audit_log",
    }
    assert TABLE_REGISTRY["review_event"].sync_push is False
    assert TABLE_REGISTRY["audit_log"].sync_pull is False
    assert TABLE_REGISTRY["ai_analysis"].sync_push is False


def test_registry_excludes_server_managed_observation_fields_from_push():
    observation = TABLE_REGISTRY["observation"]
    allowed = observation.columns - observation.server_managed - {"id"}

    assert observation.write_roles == SIGNED_IN
    assert {"status", "claimed_by", "created_by", "public_location"} & allowed == set()
    assert {"wildlife_category", "observed_at", "exact_location", "updated_at"} <= allowed


def test_admin_and_reviewer_reads_are_defined_on_server_only_analysis():
    assert TABLE_REGISTRY["ai_analysis"].read_roles == SIGNED_IN
    assert REVIEWER in TABLE_REGISTRY["observation"].read_roles
