from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


PUBLIC = "public"
CONTRIBUTOR = "contributor"
REVIEWER = "reviewer"
ADMIN = "admin"
SIGNED_IN = frozenset({CONTRIBUTOR, REVIEWER, ADMIN})
REVIEW_STAFF = frozenset({REVIEWER, ADMIN})
ALL_READERS = frozenset({PUBLIC, CONTRIBUTOR, REVIEWER, ADMIN})


@dataclass(frozen=True)
class TableDefinition:
    columns: frozenset[str]
    parent_tables: Mapping[str, str]
    read_roles: frozenset[str]
    write_roles: frozenset[str]
    sync_pull: bool
    sync_push: bool
    change_column: str | None
    scope: str
    server_managed: frozenset[str] = frozenset()


def _table(
    columns: str,
    *,
    parents: Mapping[str, str] | None = None,
    read_roles: frozenset[str] = SIGNED_IN,
    write_roles: frozenset[str] = frozenset(),
    sync_pull: bool = False,
    sync_push: bool = False,
    change_column: str | None = None,
    scope: str = "none",
    server_managed: str = "",
) -> TableDefinition:
    return TableDefinition(
        columns=frozenset(columns.split()),
        parent_tables=MappingProxyType(dict(parents or {})),
        read_roles=read_roles,
        write_roles=write_roles,
        sync_pull=sync_pull,
        sync_push=sync_push,
        change_column=change_column,
        scope=scope,
        server_managed=frozenset(server_managed.split()),
    )


TABLE_REGISTRY: Mapping[str, TableDefinition] = MappingProxyType(
    {
        "privacy_notice": _table(
            "id uuid version url effective_at created_at",
            read_roles=ALL_READERS,
            sync_pull=True,
            change_column="created_at",
            scope="public",
        ),
        "profile": _table(
            "id uuid display_name role public_attribution_enabled "
            "consent_notice_uuid consent_given_at license_accepted_at "
            "created_by created_at updated_at archived_at",
            parents={"consent_notice_uuid": "privacy_notice"},
            write_roles=SIGNED_IN,
            sync_pull=True,
            sync_push=True,
            change_column="updated_at",
            scope="owner",
            server_managed=(
                "id uuid role consent_notice_uuid consent_given_at "
                "license_accepted_at created_by created_at archived_at"
            ),
        ),
        "taxon": _table(
            "id uuid common_name scientific_name category taxonomic_rank "
            "is_sensitive_default reference_source created_by created_at "
            "updated_at archived_at",
            read_roles=ALL_READERS,
            sync_pull=True,
            change_column="updated_at",
            scope="public",
            server_managed="id uuid created_by created_at",
        ),
        "observation": _table(
            "id uuid taxon_uuid claimed_common_name claimed_scientific_name "
            "wildlife_category observed_at description habitat_notes behavior_notes "
            "exact_location location_accuracy_m is_sensitive public_location "
            "location_precision status claimed_by submitted_at status_changed_at "
            "created_by created_at updated_at archived_at",
            parents={"taxon_uuid": "taxon"},
            read_roles=ALL_READERS,
            write_roles=SIGNED_IN,
            sync_pull=True,
            sync_push=True,
            change_column="updated_at",
            scope="observation",
            server_managed=(
                "id uuid taxon_uuid public_location location_precision status "
                "claimed_by submitted_at status_changed_at created_by created_at"
            ),
        ),
        "observation_media": _table(
            "id uuid observation_uuid storage_path file_type file_size caption "
            "exif_stripped_at attached_at created_by created_at updated_at archived_at",
            parents={"observation_uuid": "observation"},
            read_roles=ALL_READERS,
            write_roles=SIGNED_IN,
            sync_pull=True,
            sync_push=True,
            change_column="updated_at",
            scope="media",
            server_managed=(
                "id uuid storage_path file_type file_size exif_stripped_at "
                "attached_at created_by created_at"
            ),
        ),
        "ai_analysis": _table(
            "id uuid observation_uuid provider model analysis_type structured_result "
            "status started_at error_message created_at updated_at",
            parents={"observation_uuid": "observation"},
            read_roles=REVIEW_STAFF | frozenset({CONTRIBUTOR}),
            sync_pull=True,
            change_column="updated_at",
            scope="analysis",
            server_managed="id uuid provider model analysis_type status started_at error_message",
        ),
        "review_event": _table(
            "id uuid observation_uuid action reason corrections previous_status "
            "new_status created_by created_at",
            parents={"observation_uuid": "observation"},
            read_roles=REVIEW_STAFF,
            sync_pull=True,
            change_column="created_at",
            scope="review_event",
            server_managed="id uuid created_by created_at",
        ),
        "audit_log": _table(
            "id uuid action entity_type entity_uuid created_by created_at",
            read_roles=frozenset(),
            change_column="created_at",
            scope="none",
            server_managed="id uuid action entity_type entity_uuid created_by created_at",
        ),
    }
)
