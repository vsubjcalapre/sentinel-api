from __future__ import annotations

from types import SimpleNamespace

import pytest

import sentinel_api.database as database_module
from sentinel_api.database import (
    MAX_BATCH_SIZE,
    MAX_PAGE_SIZE,
    DatabaseError,
    SupabaseDatabase,
)


class FakeQuery:
    def __init__(self, response=None):
        self.headers = {}
        self.response = response
        self.range_args = None
        self.upsert_args = None

    def select(self, columns):
        assert columns == "*"
        return self

    def range(self, start, end):
        self.range_args = (start, end)
        return self

    def upsert(self, rows, **kwargs):
        self.upsert_args = (rows, kwargs)
        return self

    def execute(self):
        return self.response or SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self, response=None):
        self.query = FakeQuery(response)

    def table(self, name):
        assert name == "observation"
        return self.query


def use_client(monkeypatch, response=None):
    client = FakeSupabase(response)
    monkeypatch.setattr(
        database_module,
        "get_supabase",
        lambda *, require_server_key: client,
    )
    return client


def test_list_page_is_bounded_and_passes_bearer_token(monkeypatch):
    client = use_client(monkeypatch, SimpleNamespace(data=[{"uuid": "row-1"}]))

    result = SupabaseDatabase().list_page(
        "observation",
        bearer_token="user-access-token",
        offset=20,
        limit=10,
    )

    assert result == [{"uuid": "row-1"}]
    assert client.query.range_args == (20, 29)
    assert client.query.headers["Authorization"] == "Bearer user-access-token"


def test_upsert_batch_deduplicates_identical_uuids(monkeypatch):
    client = use_client(monkeypatch)
    row = {"uuid": "observation-1", "description": "same"}

    SupabaseDatabase().upsert_batch(
        "observation",
        [row, row.copy()],
        bearer_token="user-access-token",
    )

    assert client.query.upsert_args == (
        [row],
        {"on_conflict": "uuid", "ignore_duplicates": False},
    )
    assert client.query.headers["Authorization"] == "Bearer user-access-token"


@pytest.mark.parametrize(
    ("offset", "limit"),
    [(-1, 10), (0, 0), (0, MAX_PAGE_SIZE + 1)],
)
def test_list_page_rejects_unbounded_ranges(offset, limit):
    with pytest.raises(ValueError):
        SupabaseDatabase().list_page(
            "observation",
            bearer_token="user-access-token",
            offset=offset,
            limit=limit,
        )


def test_upsert_batch_rejects_conflicting_duplicate_uuids():
    with pytest.raises(ValueError):
        SupabaseDatabase().upsert_batch(
            "observation",
            [
                {"uuid": "observation-1", "description": "first"},
                {"uuid": "observation-1", "description": "different"},
            ],
            bearer_token="user-access-token",
        )


def test_database_query_errors_are_wrapped_without_detail(monkeypatch):
    client = use_client(monkeypatch)

    def fail_execute():
        raise TimeoutError("private transport detail")

    client.query.execute = fail_execute

    with pytest.raises(DatabaseError) as error:
        SupabaseDatabase().list_page("observation", bearer_token="user-access-token")

    assert "private transport detail" not in str(error.value)


def test_batch_size_limit_is_enforced():
    rows = [{"uuid": f"row-{index}"} for index in range(MAX_BATCH_SIZE + 1)]

    with pytest.raises(ValueError):
        SupabaseDatabase().upsert_batch(
            "observation",
            rows,
            bearer_token="user-access-token",
        )
