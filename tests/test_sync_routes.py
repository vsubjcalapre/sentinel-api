from __future__ import annotations

from sentinel_api.auth import Session
from sentinel_api.config import Settings
from sentinel_api.operation_codes import OperationCode
from app import create_app


ACCOUNT = "e8b6a437-cc7d-4423-8dcf-c49d79573df2"
OBSERVATION = "40d113ec-ea6f-4d19-99b7-bcc1a45c6720"
ROW_UUID = "992718eb-2083-4f3f-9497-944a12ea1ac4"


class FakeDatabase:
    def __init__(self):
        self.calls = []
        self.pull_result = {"rows": [], "has_more": False}
        self.push_result = {"rows": [], "orphans": []}
        self.count_result = 0

    def call_rpc(self, function, parameters):
        self.calls.append((function, parameters))
        if function == "sync_pull_rows":
            return self.pull_result
        if function == "sync_push_batch":
            return self.push_result
        if function == "sync_count_rows":
            return self.count_result
        raise AssertionError(f"unexpected RPC: {function}")


def make_client(database=None, role="contributor", consent=True):
    database = database or FakeDatabase()
    session = Session(
        access_token="valid-token",
        account_uuid=ACCOUNT,
        role=role,
        display_name="Field Contributor",
        consent_current=consent,
    )
    app = create_app(
        Settings(cors_allowed_origins=frozenset()),
        database=database,
        session_verifier=lambda _token: session,
    )
    return app.test_client(), database


def test_sync_pull_is_scoped_and_hides_exact_location_for_others():
    database = FakeDatabase()
    database.pull_result = {
        "rows": [
            {
                "uuid": ROW_UUID,
                "created_by": "another-account",
                "status": "approved",
                "observed_at": "2026-06-05T10:20:30+08:00",
                "exact_location": "private",
                "public_location": "public",
                "location_accuracy_m": 2,
            }
        ],
        "has_more": True,
    }
    client, database = make_client(database)

    response = client.get(
        "/api/sync/observation?limit=10&offset=20&since=2026-06-01T00:00:00Z",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["rows"] == [
        {
            "uuid": ROW_UUID,
            "status": "approved",
            "observed_at": "2026-06-05",
            "public_location": "public",
        }
    ]
    assert data["next_offset"] == 21
    assert database.calls[0][1] == {
        "p_table": "observation",
        "p_account": ACCOUNT,
        "p_role": "contributor",
        "p_since": "2026-06-01T00:00:00+00:00",
        "p_limit": 10,
        "p_offset": 20,
    }


def test_sync_pull_requires_a_bearer_token():
    client, _database = make_client()

    response = client.get("/api/sync/observation")

    assert response.status_code == 401
    assert response.get_json()["feedback"]["opCode"] == OperationCode.AUTH_REQUIRED.value


def test_review_event_sync_is_available_only_to_review_staff():
    client, database = make_client(role="reviewer")
    response = client.get(
        "/api/sync/review_event",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    assert database.calls[0][1]["p_table"] == "review_event"

    contributor_client, contributor_database = make_client()
    denied = contributor_client.get(
        "/api/sync/review_event",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert denied.status_code == 403
    assert contributor_database.calls == []


def test_sync_count_uses_the_authenticated_scope():
    database = FakeDatabase()
    database.count_result = 12
    client, database = make_client(database)

    response = client.get(
        "/api/sync/observation/count",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    assert response.get_json()["data"] == {"table": "observation", "count": 12}
    assert database.calls[0][0] == "sync_count_rows"
    assert database.calls[0][1]["p_account"] == ACCOUNT


def test_sync_push_enforces_allowed_columns_and_reports_orphans():
    database = FakeDatabase()
    database.push_result = {
        "rows": [
            {
                "uuid": ROW_UUID,
                "status": "stale",
                "row": {
                    "uuid": ROW_UUID,
                    "created_by": ACCOUNT,
                    "updated_at": "2026-06-02T00:00:00+00:00",
                    "description": "stored value",
                },
            }
        ],
        "orphans": [
            {
                "uuid": "missing-child",
                "parent": "observation_uuid",
                "parent_uuid": OBSERVATION,
            }
        ],
    }
    client, database = make_client(database)
    row = {
        "uuid": ROW_UUID,
        "updated_at": "2026-06-01T00:00:00Z",
        "description": "stale client value",
        "wildlife_category": "bird",
        "observed_at": "2026-06-01T00:00:00Z",
        "exact_location": "SRID=4326;POINT(124.8 10.7)",
    }

    response = client.post(
        "/api/sync/observation",
        json={"rows": [row]},
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["rows"][0]["status"] == "stale"
    assert data["rows"][0]["row"]["description"] == "stored value"
    assert data["orphans"] == [
        {
            "uuid": "missing-child",
            "parent": "observation_uuid",
            "parent_uuid": OBSERVATION,
        }
    ]
    assert database.calls[0][1]["p_rows"][0]["updated_at"] == (
        "2026-06-01T00:00:00+00:00"
    )


def test_sync_push_skips_a_row_until_its_parent_arrives():
    database = FakeDatabase()
    database.push_result = {
        "rows": [],
        "orphans": [
            {
                "uuid": "40d113ec-ea6f-4d19-99b7-bcc1a45c6720",
                "parent": "observation_uuid",
                "parent_uuid": OBSERVATION,
            }
        ],
    }
    client, database = make_client(database)
    response = client.post(
        "/api/sync/observation_media",
        json={
            "rows": [
                {
                    "uuid": "40d113ec-ea6f-4d19-99b7-bcc1a45c6720",
                    "observation_uuid": OBSERVATION,
                    "updated_at": "2026-06-01T00:00:00Z",
                }
            ]
        },
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["rows"] == []
    assert response.get_json()["data"]["orphans"][0]["parent_uuid"] == OBSERVATION
    assert database.calls[0][1]["p_parent_tables"] == {
        "observation_uuid": "observation"
    }


def test_sync_push_rejects_server_managed_columns():
    client, database = make_client()

    response = client.post(
        "/api/sync/observation",
        json={
            "rows": [
                {
                    "uuid": ROW_UUID,
                    "updated_at": "2026-06-01T00:00:00Z",
                    "status": "approved",
                }
            ]
        },
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 400
    assert database.calls == []


def test_sync_push_is_bounded_to_100_rows():
    client, database = make_client()
    rows = [
        {
            "uuid": f"992718eb-2083-4f3f-9497-944a12ea1{index:02d}",
            "updated_at": "2026-06-01T00:00:00Z",
        }
        for index in range(101)
    ]

    response = client.post(
        "/api/sync/observation",
        json={"rows": rows},
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 400
    assert database.calls == []


def test_unconsented_contributor_cannot_push():
    client, database = make_client(consent=False)

    response = client.post(
        "/api/sync/observation",
        json={"rows": []},
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.CONSENT_REQUIRED.value
    )
    assert database.calls == []


def test_sync_rejects_server_only_tables():
    client, database = make_client(role="admin")

    response = client.get(
        "/api/sync/audit_log",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 404
    assert database.calls == []


def test_full_sync_is_admin_only():
    client, database = make_client(role="reviewer")

    response = client.get(
        "/api/sync/full",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 403
    assert database.calls == []


def test_full_sync_reads_every_registered_table():
    client, database = make_client(role="admin")

    response = client.get(
        "/api/sync/full",
        headers={"Authorization": "Bearer valid-token"},
    )

    assert response.status_code == 200
    tables = response.get_json()["data"]["tables"]
    assert set(tables) == {
        "privacy_notice",
        "profile",
        "taxon",
        "observation",
        "observation_media",
        "ai_analysis",
        "review_event",
    }
    assert len(database.calls) == len(tables)
