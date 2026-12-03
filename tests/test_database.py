from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from sentinel_api.database import (
    MAX_BATCH_SIZE,
    MAX_PAGE_SIZE,
    DatabaseError,
    SupabaseDatabase,
)


def test_list_page_is_bounded_and_passes_bearer_token():
    captured = {}

    def transport(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return b'[{"uuid":"row-1"}]'

    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=transport,
    )

    result = database.list_page(
        "observation",
        bearer_token="user-access-token",
        offset=20,
        limit=10,
    )

    request = captured["request"]
    assert result == [{"uuid": "row-1"}]
    assert request.method == "GET"
    assert request.get_header("Range") == "20-29"
    assert request.get_header("Range-unit") == "items"
    assert request.get_header("Authorization") == "Bearer user-access-token"
    assert 0 < captured["timeout"] < 10


def test_upsert_batch_replays_identical_uuid_only_once_in_mock_database():
    records = {}
    requests = []

    def transport(request, timeout):
        requests.append((request, timeout))
        rows = json.loads(request.data)
        for row in rows:
            records[row["uuid"]] = row
        return b""

    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=transport,
    )
    row = {"uuid": "observation-1", "description": "near the river"}

    database.upsert_batch("observation", [row], bearer_token="user-access-token")
    database.upsert_batch("observation", [row], bearer_token="user-access-token")

    request = requests[0][0]
    assert len(records) == 1
    assert records["observation-1"] == row
    assert parse_qs(urlsplit(request.full_url).query) == {"on_conflict": ["uuid"]}
    assert request.get_header("Prefer") == "resolution=merge-duplicates,return=minimal"
    assert all(0 < timeout < 10 for _, timeout in requests)


def test_upsert_batch_deduplicates_identical_uuids_in_one_request():
    payloads = []

    def transport(request, _timeout):
        payloads.append(json.loads(request.data))
        return b""

    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=transport,
    )
    row = {"uuid": "observation-1", "description": "same"}

    database.upsert_batch(
        "observation",
        [row, row.copy()],
        bearer_token="user-access-token",
    )

    assert payloads == [[row]]


@pytest.mark.parametrize(
    ("offset", "limit"),
    [(-1, 10), (0, 0), (0, MAX_PAGE_SIZE + 1)],
)
def test_list_page_rejects_unbounded_ranges(offset, limit):
    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=lambda _request, _timeout: b"[]",
    )

    with pytest.raises(ValueError):
        database.list_page(
            "observation",
            bearer_token="user-access-token",
            offset=offset,
            limit=limit,
        )


def test_upsert_batch_rejects_conflicting_duplicate_uuids():
    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=lambda _request, _timeout: b"",
    )

    with pytest.raises(ValueError):
        database.upsert_batch(
            "observation",
            [
                {"uuid": "observation-1", "description": "first"},
                {"uuid": "observation-1", "description": "different"},
            ],
            bearer_token="user-access-token",
        )


def test_database_transport_errors_are_wrapped_without_detail():
    def failing_transport(_request, _timeout):
        raise TimeoutError("private transport detail")

    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=failing_transport,
    )

    with pytest.raises(DatabaseError) as error:
        database.list_page("observation", bearer_token="user-access-token")

    assert "private transport detail" not in str(error.value)


def test_batch_size_limit_is_enforced():
    database = SupabaseDatabase(
        "https://sentinel.supabase.co",
        "public-anon-key",
        transport=lambda _request, _timeout: b"",
    )
    rows = [{"uuid": f"row-{index}"} for index in range(MAX_BATCH_SIZE + 1)]

    with pytest.raises(ValueError):
        database.upsert_batch(
            "observation",
            rows,
            bearer_token="user-access-token",
        )
