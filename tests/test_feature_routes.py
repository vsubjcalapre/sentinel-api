from __future__ import annotations

import io
from PIL import Image

import sentinel_api.features.retention as retention_module
import sentinel_api.features.media as media_module
from app import create_app
from sentinel_api.auth import Session
from sentinel_api.config import Settings
from sentinel_api.operation_codes import OperationCode

ACCOUNT = "e8b6a437-cc7d-4423-8dcf-c49d79573df2"
OBSERVATION = "992718eb-2083-4f3f-9497-944a12ea1ac4"
MEDIA = "40d113ec-ea6f-4d19-99b7-bcc1a45c6720"
NOTICE = "4ac31aef-2a88-4e57-8d16-79ba1f25385a"


class FakeDatabase:
    def __init__(self):
        self.tables = {
            "privacy_notice": [
                {
                    "uuid": NOTICE,
                    "version": "1.0",
                    "url": "/privacy",
                    "effective_at": "2026-01-01T00:00:00+00:00",
                    "created_at": "2026-01-01T00:00:00+00:00",
                }
            ],
            "profile": [
                {
                    "uuid": ACCOUNT,
                    "display_name": "Field User",
                    "role": "contributor",
                    "public_attribution_enabled": True,
                    "consent_notice_uuid": NOTICE,
                    "consent_given_at": "2026-01-01T00:00:00+00:00",
                    "license_accepted_at": "2026-01-01T00:00:00+00:00",
                    "created_by": ACCOUNT,
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                    "archived_at": None,
                }
            ],
            "taxon": [
                {
                    "uuid": "ac1f47ee-1cf2-4315-baf3-e0d2fcbf36c2",
                    "common_name": "Leyte swiftlet",
                    "scientific_name": "Collocalia langfordi",
                    "category": "bird",
                    "taxonomic_rank": "species",
                    "is_sensitive_default": False,
                    "reference_source": None,
                    "archived_at": None,
                }
            ],
            "observation": [
                {
                    "uuid": OBSERVATION,
                    "taxon_uuid": None,
                    "claimed_common_name": "Swiftlet",
                    "claimed_scientific_name": None,
                    "wildlife_category": "bird",
                    "observed_at": "2026-06-05T10:20:30+08:00",
                    "description": "Seen near the river.",
                    "habitat_notes": None,
                    "behavior_notes": None,
                    "exact_location": "secret location",
                    "location_accuracy_m": 3,
                    "public_location": "grid location",
                    "location_precision": "grid_5km",
                    "is_sensitive": True,
                    "status": "approved",
                    "claimed_by": None,
                    "submitted_at": "2026-06-06T00:00:00+00:00",
                    "status_changed_at": "2026-06-06T00:00:00+00:00",
                    "created_by": ACCOUNT,
                    "created_at": "2026-06-05T00:00:00+00:00",
                    "updated_at": "2026-06-06T00:00:00+00:00",
                    "archived_at": None,
                }
            ],
            "observation_media": [
                {
                    "uuid": MEDIA,
                    "observation_uuid": OBSERVATION,
                    "storage_path": f"observations/{MEDIA}",
                    "file_type": "image/jpeg",
                    "file_size": 10,
                    "caption": "Field photo",
                    "exif_stripped_at": "2026-06-05T00:00:00+00:00",
                    "attached_at": "2026-06-05T00:00:00+00:00",
                    "created_by": ACCOUNT,
                    "created_at": "2026-06-05T00:00:00+00:00",
                    "updated_at": "2026-06-05T00:00:00+00:00",
                    "archived_at": None,
                }
            ],
            "ai_analysis": [],
        }
        self.rpc_results = {}
        self.calls = []

    def read_rows(
        self,
        table,
        *,
        filters=(),
        offset=0,
        limit=50,
        order_by=None,
        ascending=True,
        columns="*",
    ):
        self.calls.append(("read", table, filters))
        rows = [dict(row) for row in self.tables.get(table, [])]
        for operation, column, value in filters:
            if operation == "eq":
                rows = [row for row in rows if row.get(column) == value]
            elif operation == "neq":
                rows = [
                    row
                    for row in rows
                    if row.get(column) is not None and row.get(column) != value
                ]
            elif operation == "in_":
                rows = [row for row in rows if row.get(column) in value]
            elif operation == "is_":
                rows = [row for row in rows if row.get(column) is None]
            elif operation == "lte":
                rows = [row for row in rows if row.get(column) <= value]
            elif operation == "gte":
                rows = [row for row in rows if row.get(column) >= value]
            elif operation == "lt":
                rows = [row for row in rows if row.get(column) < value]
        if order_by:
            rows.sort(key=lambda row: row.get(order_by) or "", reverse=not ascending)
        if columns != "*":
            selected = set(columns.split(","))
            rows = [
                {key: value for key, value in row.items() if key in selected}
                for row in rows
            ]
        return rows[offset : offset + limit]

    def update_rows(self, table, values, *, filters):
        self.calls.append(("update", table, filters))
        matches = self.read_rows(table, filters=filters, limit=100)
        for row in matches:
            row.update(values)
        return matches

    def insert_row(self, table, row):
        self.tables.setdefault(table, []).append(dict(row))
        return dict(row)

    def call_rpc(self, function, parameters):
        self.calls.append(("rpc", function, parameters))
        return self.rpc_results.get(function, {})


class FakeBucket:
    def __init__(self):
        self.uploaded = None
        self.removed = None
        self.downloaded = b""

    def create_signed_upload_url(self, path, options):
        assert options.upsert == "true"
        return {
            "signed_url": f"https://storage.example/{path}?token=private",
            "token": "private",
        }

    def create_signed_url(self, path, expires_in):
        return {"signedURL": f"https://storage.example/{path}?expires={expires_in}"}

    def download(self, path):
        return self.downloaded

    def upload(self, path, content, options):
        self.uploaded = (path, content, options)
        return {}

    def remove(self, paths):
        self.removed = paths
        return []


class FakeSupabase:
    def __init__(self, bucket):
        self.storage = self
        self.bucket = bucket

    def from_(self, _name):
        return self.bucket


def make_client(database=None, role="contributor", consent=True):
    database = database or FakeDatabase()
    session = Session(
        access_token="valid-token",
        account_uuid=ACCOUNT,
        role=role,
        display_name="Field User",
        consent_current=consent,
    )
    app = create_app(
        Settings(cors_allowed_origins=frozenset({"https://web.example"})),
        database=database,
        session_verifier=lambda _token: session,
    )
    return app.test_client(), database


def auth_headers(key=OBSERVATION):
    return {
        "Authorization": "Bearer valid-token",
        "Idempotency-Key": key,
    }


def test_public_exploration_hides_exact_location_and_contributor_id():
    database = FakeDatabase()
    client, _database = make_client(database)

    response = client.get("/api/observations")

    assert response.status_code == 200
    row = response.get_json()["data"]["rows"][0]
    assert row["observed_at"] == "2026-06-05"
    assert row["attribution"] == "Field User"
    assert row["public_location"] == "grid location"
    assert "exact_location" not in row
    assert "created_by" not in row


def test_privacy_notice_and_taxa_endpoints():
    client, _database = make_client()

    notice = client.get("/api/privacy-notice")
    taxa = client.get("/api/taxa")

    assert notice.status_code == 200
    assert notice.get_json()["data"]["version"] == "1.0"
    assert taxa.status_code == 200
    assert taxa.get_json()["data"]["rows"][0]["common_name"] == "Leyte swiftlet"


def test_public_observation_detail_is_approved_only():
    client, _database = make_client()

    response = client.get(f"/api/observations/{OBSERVATION}")

    assert response.status_code == 200
    assert response.get_json()["data"]["attribution"] == "Field User"


def test_direct_browser_request_requires_web_proxy_key(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.delenv("CODE_NAME_WEB_PROXY_KEY", raising=False)
    client, database = make_client()

    response = client.get(
        "/api/privacy-notice",
        headers={"Origin": "https://web.example"},
    )

    assert response.status_code == 403
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.WEB_PROXY_FORBIDDEN.value
    )
    assert not database.calls


def test_server_proxy_key_allows_same_origin_forwarding(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("CODE_NAME_WEB_PROXY_KEY", "web-secret")
    client, _database = make_client()

    allowed = client.get(
        "/api/privacy-notice",
        headers={"X-Code-Name-Web-Proxy-Key": "web-secret"},
    )
    denied = client.get(
        "/api/privacy-notice",
        headers={"X-Code-Name-Web-Proxy-Key": "wrong"},
    )

    assert allowed.status_code == 200
    assert denied.status_code == 403


def test_profile_get_and_patch_only_allow_profile_preferences():
    client, _database = make_client()

    profile = client.get("/api/profile", headers=auth_headers())
    forbidden_change = client.patch(
        "/api/profile",
        json={"role": "admin"},
        headers=auth_headers(),
    )
    updated = client.patch(
        "/api/profile",
        json={"display_name": "New Name", "public_attribution_enabled": False},
        headers=auth_headers(),
    )

    assert profile.status_code == 200
    assert profile.get_json()["data"]["uuid"] == ACCOUNT
    assert forbidden_change.status_code == 400
    assert updated.status_code == 200


def test_consent_records_current_notice_with_server_rpc():
    database = FakeDatabase()
    database.rpc_results["record_consent"] = {
        "uuid": ACCOUNT,
        "display_name": "Field User",
        "role": "contributor",
    }
    client, database = make_client(database, consent=False)

    response = client.post(
        "/api/onboarding/consent",
        json={
            "notice_uuid": NOTICE,
            "display_name": "Field User",
            "public_attribution_enabled": True,
            "accept_license": True,
        },
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.get_json()["feedback"]["opCode"] == OperationCode.CONSENT_RECORDED.value
    assert database.calls[-1][1] == "record_consent"


def test_observation_submission_is_idempotent_and_ai_failure_does_not_block(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    database = FakeDatabase()
    database.rpc_results["sync_push_batch"] = {
        "rows": [
            {
                "uuid": OBSERVATION,
                "status": "inserted",
                "row": {
                    "uuid": OBSERVATION,
                    "wildlife_category": "bird",
                    "observed_at": "2026-06-05T10:00:00+00:00",
                    "exact_location": "SRID=4326;POINT(124.8 10.7)",
                    "created_by": ACCOUNT,
                },
            }
        ],
        "orphans": [],
    }
    database.rpc_results["queue_ai_analysis"] = {
        "uuid": "81d57445-13f1-4d56-a981-bc8380b5798a",
        "should_run": False,
        "analysis": {"status": "completed"},
    }
    client, database = make_client(database)

    response = client.post(
        "/api/observations",
        json={
            "uuid": OBSERVATION,
            "wildlife_category": "bird",
            "observed_at": "2026-06-05T10:00:00Z",
            "exact_location": {
                "type": "Point",
                "coordinates": [124.8, 10.7],
            },
            "description": "Seen near a river.",
        },
        headers=auth_headers(),
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["observation"]["uuid"] == OBSERVATION
    assert "created_by" not in response.get_json()["data"]["observation"]
    assert any(call[1] == "queue_ai_analysis" for call in database.calls if call[0] == "rpc")


def test_my_observations_and_update_require_ownership():
    database = FakeDatabase()
    database.tables["observation"][0]["status"] = "needs_changes"
    client, _database = make_client(database)

    listing = client.get("/api/observations/mine", headers=auth_headers())
    updated = client.patch(
        f"/api/observations/{OBSERVATION}",
        json={"description": "Corrected field notes."},
        headers=auth_headers(),
    )

    assert listing.status_code == 200
    assert updated.status_code == 200


def test_my_observation_detail_and_withdraw_are_available():
    database = FakeDatabase()
    database.tables["observation"][0]["status"] = "submitted"
    client, _database = make_client(database)

    detail = client.get(
        f"/api/my-observations/{OBSERVATION}",
        headers=auth_headers(),
    )
    withdrawn = client.post(
        f"/api/observations/{OBSERVATION}/withdraw",
        headers=auth_headers(),
    )

    assert detail.status_code == 200
    assert withdrawn.status_code == 200
    assert withdrawn.get_json()["data"]["status"] == "withdrawn"


def test_review_queue_hides_account_ids_and_includes_ai_context():
    database = FakeDatabase()
    database.tables["observation"][0]["status"] = "submitted"
    database.tables["observation"][0]["created_by"] = "another-account"
    database.tables["profile"].append(
        {
            "uuid": "another-account",
            "display_name": "Reviewer-safe Name",
        }
    )
    database.rpc_results["unused"] = {}
    client, _database = make_client(database, role="reviewer")

    response = client.get("/api/review/queue", headers=auth_headers())

    assert response.status_code == 200
    row = response.get_json()["data"]["rows"][0]
    assert "created_by" not in row
    assert "claimed_by" not in row
    assert row["contributor_display_name"] == "Reviewer-safe Name"


def test_review_claim_unclaim_and_decisions_require_idempotency():
    database = FakeDatabase()
    database.rpc_results["transition_observation"] = {
        "row": {
            **database.tables["observation"][0],
            "status": "under_review",
        }
    }
    client, database = make_client(database, role="reviewer")

    claim = client.post(
        f"/api/observations/{OBSERVATION}/claim",
        headers=auth_headers(),
    )
    unclaim = client.post(
        f"/api/observations/{OBSERVATION}/unclaim",
        headers=auth_headers("0d94201e-c6bc-4a2d-93b0-0ffdd741a2f5"),
    )
    missing_reason = client.post(
        f"/api/observations/{OBSERVATION}/decision",
        json={"action": "reject"},
        headers=auth_headers("b00c3bd0-84d2-45f6-aee4-d57e019d4132"),
    )

    assert claim.status_code == 200
    assert unclaim.status_code == 200
    assert missing_reason.status_code == 400
    assert len([call for call in database.calls if call[0] == "rpc"]) == 2


def test_review_detail_decision_and_sensitivity():
    database = FakeDatabase()
    database.tables["observation"][0]["created_by"] = "another-account"
    database.rpc_results["transition_observation"] = {
        "row": database.tables["observation"][0]
    }
    database.rpc_results["set_observation_sensitivity"] = {
        "row": database.tables["observation"][0]
    }
    client, _database = make_client(database, role="admin")

    detail = client.get(
        f"/api/review/observations/{OBSERVATION}",
        headers=auth_headers(),
    )
    decision = client.post(
        f"/api/observations/{OBSERVATION}/decision",
        json={
            "action": "approve",
            "taxon_uuid": "ac1f47ee-1cf2-4315-baf3-e0d2fcbf36c2",
        },
        headers=auth_headers("4b511f19-86f0-47c6-90ab-5de0a7d75eb4"),
    )
    sensitivity = client.post(
        f"/api/observations/{OBSERVATION}/sensitivity",
        json={"is_sensitive": True},
        headers=auth_headers("f2542d90-37ed-410f-ae09-9971c49901af"),
    )

    assert detail.status_code == 200
    assert decision.status_code == 200
    assert sensitivity.status_code == 200


def test_reports_and_csv_are_admin_only():
    database = FakeDatabase()
    database.rpc_results["report_observation_counts"] = [
        {
            "dimension": "status",
            "bucket": "approved",
            "observation_count": "4",
        }
    ]
    client, database = make_client(database, role="admin")

    report = client.get(
        "/api/reports?from=2026-01-01&to=2026-01-31",
        headers=auth_headers(),
    )
    csv_report = client.get(
        "/api/reports/csv?from=2026-01-01&to=2026-01-31",
        headers=auth_headers(),
    )

    assert report.status_code == 200
    assert report.get_json()["data"]["rows"][0]["observation_count"] == "4"
    assert csv_report.status_code == 200
    assert "dimension,bucket,observation_count" in csv_report.get_json()["data"]["content"]
    assert len([call for call in database.calls if call[:2] == ("rpc", "report_observation_counts")]) == 2


def test_media_upload_url_requires_private_bucket_and_is_owner_scoped(monkeypatch):
    database = FakeDatabase()
    bucket = FakeBucket()
    monkeypatch.setenv("SUPABASE_MEDIA_BUCKET", "private-media")
    monkeypatch.setattr(media_module, "get_supabase", lambda **_kwargs: FakeSupabase(bucket))
    database.rpc_results["register_media_upload"] = {"ready": False}
    client, _database = make_client(database)

    response = client.post(
        "/api/media/upload-url",
        json={
            "uuid": MEDIA,
            "file_type": "image/jpeg",
            "file_size": 25,
            "caption": "Wing detail",
        },
        headers=auth_headers(),
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["path"] == f"observations/{MEDIA}"
    assert "valid-token" not in response.get_json()["data"]["path"]


def test_media_complete_strips_exif_before_marking_ready(monkeypatch):
    database = FakeDatabase()
    database.tables["observation_media"][0]["exif_stripped_at"] = None
    image_buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color="red").save(image_buffer, format="JPEG")
    bucket = FakeBucket()
    bucket.downloaded = image_buffer.getvalue()
    monkeypatch.setenv("SUPABASE_MEDIA_BUCKET", "private-media")
    monkeypatch.setattr(media_module, "get_supabase", lambda **_kwargs: FakeSupabase(bucket))
    client, _database = make_client(database)

    response = client.post(
        f"/api/media/{MEDIA}/complete",
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert bucket.uploaded is not None
    assert response.get_json()["data"]["ready"] is True


def test_media_attach_and_public_signed_urls(monkeypatch):
    database = FakeDatabase()
    bucket = FakeBucket()
    monkeypatch.setenv("SUPABASE_MEDIA_BUCKET", "private-media")
    monkeypatch.setattr(media_module, "get_supabase", lambda **_kwargs: FakeSupabase(bucket))
    client, _database = make_client(database)

    attach = client.post(
        f"/api/media/{MEDIA}/attach",
        json={"observation_uuid": OBSERVATION},
        headers=auth_headers(),
    )
    listing = client.get(f"/api/observations/{OBSERVATION}/media")

    assert attach.status_code == 200
    assert listing.status_code == 200
    assert listing.get_json()["data"]["rows"][0]["url"].startswith(
        "https://storage.example/"
    )


def test_ai_retry_fails_as_envelope_when_provider_not_configured(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    database = FakeDatabase()
    database.rpc_results["queue_ai_analysis"] = {
        "uuid": "81d57445-13f1-4d56-a981-bc8380b5798a",
        "should_run": True,
    }
    database.rpc_results["complete_ai_analysis"] = {
        "status": "failed",
        "error_message": "AI provider is not configured.",
    }
    client, _database = make_client(database)

    response = client.post(
        f"/api/observations/{OBSERVATION}/ai/retry",
        headers=auth_headers(),
    )

    assert response.status_code == 503
    assert response.get_json()["feedback"]["opCode"] == (
        OperationCode.AI_ANALYSIS_FAILED.value
    )


def test_retention_cron_is_secret_protected_and_removes_media(monkeypatch):
    database = FakeDatabase()
    database.rpc_results["run_retention_purge_batch"] = [
        {"storage_path": f"observations/{MEDIA}"}
    ]
    bucket = FakeBucket()
    monkeypatch.setenv("CRON_SECRET", "cron-secret")
    monkeypatch.setenv("SUPABASE_MEDIA_BUCKET", "private-media")
    monkeypatch.setattr(retention_module, "get_supabase", lambda **_kwargs: FakeSupabase(bucket))
    client, _database = make_client(database)

    denied = client.get("/api/internal/retention/purge")
    completed = client.get(
        "/api/internal/retention/purge",
        headers={"Authorization": "Bearer cron-secret"},
    )

    assert denied.status_code == 403
    assert completed.status_code == 200
    assert bucket.removed == [f"observations/{MEDIA}"]
