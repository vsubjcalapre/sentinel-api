from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from app import create_app
from sentinel_api.config import Settings
from sentinel_api.database import QueryFilter
from sentinel_api.operation_codes import OperationCode
from sentinel_api.storage import StorageError


class FakeDatabase:
    """In-memory stub implementing the SupabaseDatabase read interface."""

    def __init__(self, tables: Mapping[str, list[dict[str, object]]] | None = None) -> None:
        self.tables: dict[str, list[dict[str, object]]] = {
            name: [dict(row) for row in rows]
            for name, rows in (tables or {}).items()
        }
        self.calls: list[dict[str, object]] = []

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
        self.calls.append(
            {
                "table": table,
                "filters": filters,
                "columns": list(columns) if columns is not None else None,
                "order_by": order_by,
                "descending": descending,
                "offset": offset,
                "limit": limit,
            }
        )
        rows = [dict(row) for row in self.tables.get(table, [])]
        rows = self._filter_rows(rows, filters)
        if order_by is not None:
            clauses = [(order_by, descending)] if isinstance(order_by, str) else list(order_by)
            for col, is_desc in reversed(clauses):
                rows.sort(
                    key=lambda row, c=col: (row.get(c) is None, row.get(c)),
                    reverse=is_desc,
                )
        sliced = rows[offset : offset + limit]
        if columns is not None:
            col_set = set(columns)
            sliced = [{k: v for k, v in row.items() if k in col_set} for row in sliced]
        return sliced

    def get_one(
        self,
        table: str,
        *,
        filters: Mapping[str, object] | Sequence[QueryFilter],
        columns: Sequence[str] | None = None,
    ) -> dict[str, object] | None:
        rows = self.list_page(table, filters=filters, columns=columns, offset=0, limit=1)
        return rows[0] if rows else None

    @staticmethod
    def _filter_rows(
        rows: list[dict[str, object]],
        filters: Mapping[str, object] | Sequence[QueryFilter] | None,
    ) -> list[dict[str, object]]:
        if not filters:
            return rows
        items: Sequence[QueryFilter] = (
            [QueryFilter(column=k, operator="eq", value=v) for k, v in filters.items()]
            if isinstance(filters, Mapping)
            else filters
        )
        matched: list[dict[str, object]] = []
        for row in rows:
            if all(FakeDatabase._matches(row, flt) for flt in items):
                matched.append(row)
        return matched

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
            return FakeDatabase._comparable(val) >= FakeDatabase._comparable(flt.value)
        if flt.operator == "lt":
            return FakeDatabase._comparable(val) < FakeDatabase._comparable(flt.value)
        if flt.operator == "lte":
            return FakeDatabase._comparable(val) <= FakeDatabase._comparable(flt.value)
        if flt.operator == "gt":
            return FakeDatabase._comparable(val) > FakeDatabase._comparable(flt.value)
        raise AssertionError(f"Unsupported filter operator in FakeDatabase: {flt.operator}")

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
        signed_urls: Mapping[str, str] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.signed_urls = dict(signed_urls or {})
        self.error = error
        self.calls: list[list[tuple[str, object]]] = []

    def create_signed_read_urls(
        self,
        items: Sequence[tuple[str, object]],
        *,
        expires_in: int = 300,
    ) -> dict[str, str]:
        self.calls.append(list(items))
        if self.error is not None:
            raise self.error
        result: dict[str, str] = {}
        for path, exif_stripped_at in items:
            if not exif_stripped_at:
                raise ValueError("cannot issue signed read URL before exif_stripped_at is set")
            if path in self.signed_urls:
                result[path] = self.signed_urls[path]
        return result


_PUBLIC_FORBIDDEN_KEYS = {
    "exactLocation", "exact_location", "createdBy", "created_by",
    "contributorId", "contributor_id", "accountUuid", "account_uuid",
    "internalContributorId", "internal_contributor_id", "userId", "user_id",
    "authUserId", "auth_user_id", "email", "emailAddress", "email_address",
    "aiAnalysis", "ai_analysis", "reviewHistory", "review_history",
    "claimedBy", "claimed_by", "locationAccuracyM", "storagePath",
}


def _assert_no_private_json(value: object, *, private_values: Sequence[str] = ()) -> None:
    if isinstance(value, Mapping):
        forbidden = _PUBLIC_FORBIDDEN_KEYS & set(value)
        assert not forbidden, forbidden
        for nested in value.values():
            _assert_no_private_json(nested, private_values=private_values)
    elif isinstance(value, list):
        for nested in value:
            _assert_no_private_json(nested, private_values=private_values)
    elif isinstance(value, str):
        for private_value in private_values:
            assert private_value not in value


def make_client(
    tables: Mapping[str, list[dict[str, object]]] | None = None,
    *,
    storage: FakeStorage | None = None,
):
    db = FakeDatabase(tables)
    app = create_app(
        Settings.from_environment({}),
        db=db,
        storage=storage or FakeStorage(),
    )
    return app.test_client(), db


def test_list_taxa_returns_only_live_taxa_ordered_by_common_name_and_ignores_auth():
    client, _ = make_client(
        {
            "taxon": [
                {
                    "id": 2,
                    "uuid": "11111111-1111-4111-8111-111111111111",
                    "commonName": "Rufous Hornbill",
                    "scientificName": "Buceros hydrocorax",
                    "category": "bird",
                    "taxonomicRank": "species",
                    "isSensitiveDefault": True,
                    "referenceSource": "IUCN",
                    "archivedAt": None,
                },
                {
                    "id": 1,
                    "uuid": "22222222-2222-4222-8222-222222222222",
                    "commonName": "Collared Kingfisher",
                    "scientificName": None,
                    "category": "bird",
                    "taxonomicRank": "species",
                    "isSensitiveDefault": False,
                    "referenceSource": None,
                    "archivedAt": None,
                },
                {
                    "id": 3,
                    "uuid": "33333333-3333-4333-8333-333333333333",
                    "commonName": "Archived Beetle",
                    "scientificName": "Lucanus cervus",
                    "category": "insect",
                    "taxonomicRank": "species",
                    "isSensitiveDefault": False,
                    "referenceSource": None,
                    "archivedAt": "2026-11-01T00:00:00Z",
                },
            ]
        }
    )

    response = client.get(
        "/v1/taxa",
        headers={"Authorization": "Bearer expired-or-garbage-token"},
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "data": [
            {
                "id": "22222222-2222-4222-8222-222222222222",
                "commonName": "Collared Kingfisher",
                "scientificName": None,
                "category": "bird",
                "sensitiveByDefault": False,
            },
            {
                "id": "11111111-1111-4111-8111-111111111111",
                "commonName": "Rufous Hornbill",
                "scientificName": "Buceros hydrocorax",
                "category": "bird",
                "sensitiveByDefault": True,
            },
        ],
        "feedback": {
            "opCode": OperationCode.TAXA_LISTED.value,
            "message": "Taxa retrieved.",
        },
    }


def test_list_taxa_supports_pagination_and_rejects_invalid_params():
    client, _ = make_client(
        {
            "taxon": [
                {
                    "uuid": "11111111-1111-4111-8111-111111111111",
                    "commonName": "Alpha",
                    "scientificName": "Alpha sp.",
                    "category": "insect",
                    "isSensitiveDefault": False,
                    "archivedAt": None,
                },
                {
                    "uuid": "22222222-2222-4222-8222-222222222222",
                    "commonName": "Beta",
                    "scientificName": "Beta sp.",
                    "category": "mammal",
                    "isSensitiveDefault": True,
                    "archivedAt": None,
                },
            ]
        }
    )

    page = client.get("/v1/taxa?limit=1&offset=1")
    assert page.status_code == 200
    assert [item["commonName"] for item in page.get_json()["data"]] == ["Beta"]

    for bad_query in ("limit=0", "limit=101", "limit=abc", "offset=-1", "offset=xyz"):
        bad = client.get(f"/v1/taxa?{bad_query}")
        assert bad.status_code == 400
        assert bad.get_json()["feedback"]["opCode"] == OperationCode.VALIDATION_ERROR.value


def _ewkb_point_hex(lng: float, lat: float) -> str:
    import struct

    return struct.pack("<BII2d", 1, 0x20000001, 4326, lng, lat).hex().upper()


def _sample_tables() -> dict[str, list[dict[str, object]]]:
    return {
        "taxon": [
            {
                "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "commonName": "Collared Kingfisher",
                "scientificName": "Todiramphus chloris",
                "category": "bird",
                "isSensitiveDefault": False,
                "archivedAt": None,
            },
            {
                "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
                "commonName": "Philippine Tarsier",
                "scientificName": "Carlito syrichta",
                "category": "mammal",
                "isSensitiveDefault": True,
                "archivedAt": "2026-11-30T00:00:00Z",  # archived after approval
            },
        ],
        "profile": [
            {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
                "displayName": "  Elena Santos  ",
                "publicAttributionEnabled": True,
                "archivedAt": None,
            },
            {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2",
                "displayName": "Private Person",
                "publicAttributionEnabled": False,
                "archivedAt": None,
            },
            {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb3",
                "displayName": "Archived User",
                "publicAttributionEnabled": True,
                "archivedAt": "2026-11-01T00:00:00Z",
            },
            {
                "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb4",
                "displayName": "   ",
                "publicAttributionEnabled": True,
                "archivedAt": None,
            },
        ],
        "observation": [
            {
                "uuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
                "taxonUuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "wildlifeCategory": "bird",
                # 2026-11-18T16:30:00Z == 2026-11-19T00:30:00+08:00 (Asia/Manila)
                "observedAt": "2026-11-18T16:30:00Z",
                "description": "Perched on mangrove branch.",
                "habitatNotes": "Coastal mangrove",
                "behaviorNotes": "Scanning water",
                "exactLocation": {"type": "Point", "coordinates": [124.7912, 10.7445]},
                "publicLocation": {"type": "Point", "coordinates": [124.7912, 10.7445]},
                "locationAccuracyM": 8.5,
                "isSensitive": False,
                "locationPrecision": "exact",
                "status": "approved",
                "claimedBy": "dddddddd-dddd-4ddd-8ddd-ddddddddddd1",
                "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
                "archivedAt": None,
                "aiAnalysis": {"suggestedTaxonName": "Secret AI"},
            },
            {
                "uuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc2",
                "taxonUuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
                "wildlifeCategory": "mammal",
                "observedAt": "2026-11-22T02:00:00Z",
                "description": None,
                "habitatNotes": "Secondary forest",
                "behaviorNotes": None,
                "exactLocation": {"type": "Point", "coordinates": [124.7999, 10.7499]},
                "publicLocation": _ewkb_point_hex(124.8, 10.75),
                "locationAccuracyM": 12.0,
                # raw isSensitive=False, but taxon default triggered grid_5km
                "isSensitive": False,
                "locationPrecision": "grid_5km",
                "status": "approved",
                "claimedBy": None,
                "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2",
                "archivedAt": None,
            },
            {
                "uuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc3",
                "taxonUuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "wildlifeCategory": "bird",
                "observedAt": "2026-11-20T05:00:00Z",
                "description": "Not approved yet",
                "exactLocation": {"type": "Point", "coordinates": [124.7, 10.7]},
                "publicLocation": {"type": "Point", "coordinates": [124.7, 10.7]},
                "isSensitive": False,
                "locationPrecision": "exact",
                "status": "pending",
                "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
                "archivedAt": None,
            },
            {
                "uuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc4",
                "taxonUuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "wildlifeCategory": "bird",
                "observedAt": "2026-11-21T05:00:00Z",
                "description": "Archived approved row",
                "exactLocation": {"type": "Point", "coordinates": [124.7, 10.7]},
                "publicLocation": {"type": "Point", "coordinates": [124.7, 10.7]},
                "isSensitive": False,
                "locationPrecision": "exact",
                "status": "approved",
                "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
                "archivedAt": "2026-11-25T00:00:00Z",
            },
        ],
        "observation_media": [
            {
                "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1",
                "observationUuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
                "storagePath": "observations/unstripped-first.jpg",
                "exifStrippedAt": None,
                "createdAt": "2026-11-18T16:31:00Z",
                "archivedAt": None,
            },
            {
                "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee2",
                "observationUuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
                "storagePath": "observations/stripped-second.jpg",
                "exifStrippedAt": "2026-11-18T16:32:00Z",
                "createdAt": "2026-11-18T16:33:00Z",
                "archivedAt": None,
            },
            {
                "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee3",
                "observationUuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
                "storagePath": "observations/stripped-first.jpg",
                "exifStrippedAt": "2026-11-18T16:32:00Z",
                "createdAt": "2026-11-18T16:32:00Z",
                "archivedAt": None,
            },
            {
                "uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee4",
                "observationUuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
                "storagePath": "observations/archived-stripped.jpg",
                "exifStrippedAt": "2026-11-18T16:31:30Z",
                "createdAt": "2026-11-18T16:31:30Z",
                "archivedAt": "2026-11-19T00:00:00Z",
            },
        ],
    }


def test_list_observations_projects_public_fields_and_enforces_privacy_invariants():
    storage = FakeStorage(
        {
            "observations/stripped-first.jpg": "https://cdn.example/signed/first",
            "observations/stripped-second.jpg": "https://cdn.example/signed/second",
            "observations/unstripped-first.jpg": "https://cdn.example/signed/SHOULD-NEVER-APPEAR",
        }
    )
    client, _ = make_client(_sample_tables(), storage=storage)

    response = client.get(
        "/v1/observations",
        headers={"Authorization": "Bearer expired-token"},
    )

    assert response.status_code == 200
    payload = response.get_json()
    _assert_no_private_json(
        payload,
        private_values=(
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2",
            "Secret AI",
        ),
    )
    assert payload["feedback"] == {
        "opCode": OperationCode.OBSERVATIONS_LISTED.value,
        "message": "Observations retrieved.",
    }
    assert payload["data"] == [
        {
            "id": "cccccccc-cccc-4ccc-8ccc-ccccccccccc2",
            "taxon": {
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
                "commonName": "Philippine Tarsier",
                "scientificName": "Carlito syrichta",
                "category": "mammal",
                "sensitiveByDefault": True,
            },
            "observedOn": "2026-11-22",
            "publicLocation": {
                "latitude": 10.75,
                "longitude": 124.8,
                "isGridMasked": True,
                "gridPrecisionKm": 5,
            },
            "isSensitive": True,
            "attribution": "Anonymous Contributor",
            "license": "CC BY-NC 4.0",
            "thumbnailUrl": None,
        },
        {
            "id": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
            "taxon": {
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "commonName": "Collared Kingfisher",
                "scientificName": "Todiramphus chloris",
                "category": "bird",
                "sensitiveByDefault": False,
            },
            "observedOn": "2026-11-19",
            "publicLocation": {
                "latitude": 10.7445,
                "longitude": 124.7912,
                "isGridMasked": False,
                "gridPrecisionKm": None,
            },
            "isSensitive": False,
            "attribution": "Elena Santos",
            "license": "CC BY-NC 4.0",
            "thumbnailUrl": "https://cdn.example/signed/first",
        },
    ]

    raw_text = response.get_data(as_text=True)
    for forbidden in (
        "exactLocation",
        "createdBy",
        "created_by",
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2",
        "aiAnalysis",
        "Secret AI",
        "claimedBy",
        "locationAccuracyM",
        "storagePath",
        "SHOULD-NEVER-APPEAR",
        "124.7999",
        "10.7499",
    ):
        assert forbidden not in raw_text


def test_list_observations_filters_by_category_and_manila_dates_and_validates_query():
    client, _ = make_client(_sample_tables())

    by_category = client.get("/v1/observations?category=bird")
    assert by_category.status_code == 200
    assert [row["id"] for row in by_category.get_json()["data"]] == [
        "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
    ]

    # 2026-11-18T16:30:00Z is 2026-11-19 in Asia/Manila
    on_manila_day = client.get("/v1/observations?date_from=2026-11-19&date_to=2026-11-19")
    assert on_manila_day.status_code == 200
    assert [row["id"] for row in on_manila_day.get_json()["data"]] == [
        "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
    ]

    before_manila_day = client.get("/v1/observations?date_to=2026-11-18")
    assert before_manila_day.status_code == 200
    assert before_manila_day.get_json()["data"] == []

    for bad_query in (
        "category=plant",
        "date_from=2026-13-01",
        "date_to=not-a-date",
        "date_from=2026-11-25&date_to=2026-11-20",
        "limit=0",
        "limit=101",
        "offset=-1",
    ):
        bad = client.get(f"/v1/observations?{bad_query}")
        assert bad.status_code == 400
        assert bad.get_json()["feedback"]["opCode"] == OperationCode.VALIDATION_ERROR.value


def test_list_observations_attribution_fallbacks_for_erased_archived_missing_and_blank_profiles():
    tables = _sample_tables()
    base_obs = dict(tables["observation"][0])
    tables["observation"] = [
        {**base_obs, "uuid": "cccccccc-cccc-4ccc-8ccc-aaaaaaaaaaa1", "createdBy": None},
        {
            **base_obs,
            "uuid": "cccccccc-cccc-4ccc-8ccc-aaaaaaaaaaa2",
            "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb3",  # archived
        },
        {
            **base_obs,
            "uuid": "cccccccc-cccc-4ccc-8ccc-aaaaaaaaaaa3",
            "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb4",  # blank name
        },
        {
            **base_obs,
            "uuid": "cccccccc-cccc-4ccc-8ccc-aaaaaaaaaaa4",
            "createdBy": "bbbbbbbb-bbbb-4bbb-8bbb-999999999999",  # missing profile
        },
    ]
    tables["observation_media"] = []
    client, _ = make_client(tables)

    response = client.get("/v1/observations")
    assert response.status_code == 200
    assert [row["attribution"] for row in response.get_json()["data"]] == [
        "Anonymous Contributor",
        "Anonymous Contributor",
        "Anonymous Contributor",
        "Anonymous Contributor",
    ]


def test_get_observation_detail_returns_notes_ordered_stripped_photos_and_enforces_privacy():
    storage = FakeStorage(
        {
            "observations/stripped-first.jpg": "https://cdn.example/signed/first",
            "observations/stripped-second.jpg": "https://cdn.example/signed/second",
            "observations/unstripped-first.jpg": "https://cdn.example/signed/UNSTRIPPED",
        }
    )
    client, _ = make_client(_sample_tables(), storage=storage)

    response = client.get(
        "/v1/observations/cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
        headers={"Authorization": "Bearer expired-token"},
    )

    assert response.status_code == 200
    detail_payload = response.get_json()
    _assert_no_private_json(
        detail_payload,
        private_values=(
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
            "Secret AI",
            "UNSTRIPPED",
        ),
    )
    assert detail_payload == {
        "data": {
            "id": "cccccccc-cccc-4ccc-8ccc-ccccccccccc1",
            "taxon": {
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "commonName": "Collared Kingfisher",
                "scientificName": "Todiramphus chloris",
                "category": "bird",
                "sensitiveByDefault": False,
            },
            "observedOn": "2026-11-19",
            "publicLocation": {
                "latitude": 10.7445,
                "longitude": 124.7912,
                "isGridMasked": False,
                "gridPrecisionKm": None,
            },
            "isSensitive": False,
            "attribution": "Elena Santos",
            "license": "CC BY-NC 4.0",
            "thumbnailUrl": "https://cdn.example/signed/first",
            "description": "Perched on mangrove branch.",
            "habitatNotes": "Coastal mangrove",
            "behaviorNotes": "Scanning water",
            "photoUrls": [
                "https://cdn.example/signed/first",
                "https://cdn.example/signed/second",
            ],
        },
        "feedback": {
            "opCode": OperationCode.OBSERVATION_OK.value,
            "message": "Observation retrieved.",
        },
    }

    raw_text = response.get_data(as_text=True)
    for forbidden in (
        "exactLocation",
        "createdBy",
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
        "aiAnalysis",
        "Secret AI",
        "claimedBy",
        "locationAccuracyM",
        "storagePath",
        "UNSTRIPPED",
    ):
        assert forbidden not in raw_text


def test_get_observation_detail_returns_404_for_malformed_missing_non_approved_or_archived():
    client, db = make_client(_sample_tables())

    malformed = client.get("/v1/observations/not-a-uuid")
    assert malformed.status_code == 404
    assert malformed.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value
    assert db.calls == []

    for obs_id in (
        "ffffffff-ffff-4fff-8fff-ffffffffffff",  # missing
        "cccccccc-cccc-4ccc-8ccc-ccccccccccc3",  # pending
        "cccccccc-cccc-4ccc-8ccc-ccccccccccc4",  # archived approved
    ):
        resp = client.get(f"/v1/observations/{obs_id}")
        assert resp.status_code == 404
        assert resp.get_json()["feedback"]["opCode"] == OperationCode.NOT_FOUND.value


def test_get_observation_detail_omits_missing_signed_item_and_returns_503_on_storage_failure():
    partial_storage = FakeStorage(
        {
            # first photo omitted by batch signer; second photo succeeds
            "observations/stripped-second.jpg": "https://cdn.example/signed/second",
        }
    )
    client, _ = make_client(_sample_tables(), storage=partial_storage)
    resp = client.get("/v1/observations/cccccccc-cccc-4ccc-8ccc-ccccccccccc1")
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data["photoUrls"] == ["https://cdn.example/signed/second"]
    assert data["thumbnailUrl"] == "https://cdn.example/signed/second"

    broken_client, _ = make_client(
        _sample_tables(),
        storage=FakeStorage(error=StorageError("upstream storage timeout")),
    )
    broken = broken_client.get("/v1/observations/cccccccc-cccc-4ccc-8ccc-ccccccccccc1")
    assert broken.status_code == 503
    assert broken.get_json()["feedback"]["opCode"] == OperationCode.SERVICE_UNAVAILABLE.value
    assert "upstream storage timeout" not in broken.get_data(as_text=True)


def test_list_observations_uses_uuid_desc_tiebreaker_for_equal_observed_at():
    tables = _sample_tables()
    base = dict(tables["observation"][0])
    tables["observation"] = [
        {**base, "uuid": "cccccccc-cccc-4ccc-8ccc-000000000001", "observedAt": "2026-11-20T04:00:00Z"},
        {**base, "uuid": "cccccccc-cccc-4ccc-8ccc-000000000003", "observedAt": "2026-11-20T04:00:00Z"},
        {**base, "uuid": "cccccccc-cccc-4ccc-8ccc-000000000002", "observedAt": "2026-11-20T04:00:00Z"},
    ]
    tables["observation_media"] = []
    client, _ = make_client(tables)

    response = client.get("/v1/observations")
    assert response.status_code == 200
    assert [row["id"] for row in response.get_json()["data"]] == [
        "cccccccc-cccc-4ccc-8ccc-000000000003",
        "cccccccc-cccc-4ccc-8ccc-000000000002",
        "cccccccc-cccc-4ccc-8ccc-000000000001",
    ]
