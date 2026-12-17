from __future__ import annotations

import csv
from datetime import date
from io import StringIO

import pytest

import app as app_module
from app import create_app
from sentinel_api.config import Settings
from sentinel_api.jwt_verifier import Session
from sentinel_api.operation_codes import OperationCode

REPORT_ROWS = [
    {"dimension": "status", "bucket": "pending", "observationCount": "<5"},
    {"dimension": "status", "bucket": "approved", "observationCount": "12"},
    {"dimension": "category", "bucket": "other", "observationCount": "<5"},
    {"dimension": "category", "bucket": "bird", "observationCount": "8"},
    {"dimension": "month", "bucket": "2026-01", "observationCount": "<5"},
    {"dimension": "total", "bucket": "contributors", "observationCount": "3"},
]

ACCOUNTS = {
    "admin-token": ("admin-account", "administrator"),
    "reviewer-token": ("reviewer-account", "reviewer"),
    "contributor-token": ("contributor-account", "contributor"),
}


class FakeDatabase:
    def __init__(self, report_rows=REPORT_ROWS) -> None:
        self.report_ranges: list[tuple[date, date]] = []
        self.report_rows = report_rows

    def get_by_uuid(self, table: str, account_uuid: str):
        assert table == "profile"
        role = {
            "admin-account": "administrator",
            "reviewer-account": "reviewer",
            "contributor-account": "contributor",
        }[account_uuid]
        return {
            "role": role,
            "displayName": "Test user",
            "archivedAt": None,
        }

    def report_observation_counts(self, date_from: date, date_to: date):
        self.report_ranges.append((date_from, date_to))
        return self.report_rows


def _verifier(token: str) -> Session | None:
    account = ACCOUNTS.get(token)
    if account is None:
        return None
    return Session(access_token=token, account_uuid=account[0])


def _make_client(report_rows=REPORT_ROWS):
    database = FakeDatabase(report_rows)
    app = create_app(Settings(), verifier=_verifier, db=database)
    return app.test_client(), database


def _auth(token: str = "admin-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _op_code(response) -> str:
    return response.get_json()["feedback"]["opCode"]


@pytest.mark.parametrize("format_query", ["", "&format=json"])
def test_administrator_get_returns_report_summary_and_records_json_access(
    monkeypatch,
    format_query,
):
    client, database = _make_client()
    access_records = []
    monkeypatch.setattr(
        app_module,
        "record_report_access",
        lambda actor, date_from, date_to, format: access_records.append(
            (actor.account_uuid, date_from, date_to, format)
        ),
    )

    response = client.get(
        f"/v1/reports?date_from=2026-01-01&date_to=2026-01-31{format_query}",
        headers=_auth(),
    )

    assert response.status_code == 200
    assert _op_code(response) == OperationCode.REPORT_GENERATED.value
    report = response.get_json()["data"]
    assert set(report) == {
        "dateFrom",
        "dateTo",
        "totalContributors",
        "byStatus",
        "byCategory",
        "byMonth",
    }
    assert report["dateFrom"] == "2026-01-01"
    assert report["dateTo"] == "2026-01-31"
    assert report["totalContributors"] == 3
    assert report["byStatus"] == {
        "pending": "<5",
        "claimed": "<5",
        "needs_changes": "<5",
        "approved": 12,
        "rejected": "<5",
        "withdrawn": "<5",
    }
    assert report["byCategory"] == {
        "bird": 8,
        "mammal": "<5",
        "reptile": "<5",
        "amphibian": "<5",
        "insect": "<5",
        "other": "<5",
    }
    assert report["byMonth"] == [{"month": "2026-01", "count": "<5"}]
    assert database.report_ranges == [(date(2026, 1, 1), date(2026, 1, 31))]
    assert access_records == [
        ("admin-account", date(2026, 1, 1), date(2026, 1, 31), "json")
    ]


@pytest.mark.parametrize("token", ["reviewer-token", "contributor-token"])
def test_non_administrator_gets_forbidden(token):
    client, database = _make_client()

    response = client.get(
        "/v1/reports?date_from=2026-01-01&date_to=2026-01-31",
        headers=_auth(token),
    )

    assert response.status_code == 403
    assert _op_code(response) == OperationCode.FORBIDDEN.value
    assert database.report_ranges == []


def test_reports_rejects_missing_authentication():
    client, database = _make_client()

    response = client.get(
        "/v1/reports?date_from=2026-01-01&date_to=2026-01-31"
    )

    assert response.status_code == 401
    assert _op_code(response) == OperationCode.AUTH_REQUIRED.value
    assert database.report_ranges == []


@pytest.mark.parametrize(
    "query",
    [
        "date_to=2026-01-31",
        "date_from=2026-01-01",
        "date_from=2026-02-30&date_to=2026-03-01",
        "date_from=2026-01-01&date_to=not-a-date",
        "date_from=2026-02-01&date_to=2026-01-31",
        "date_from=2026-01-01&date_to=2026-01-31&format=",
        "date_from=2026-01-01&date_to=2026-01-31&format=xml",
    ],
)
def test_invalid_report_query_returns_validation_error(query):
    client, database = _make_client()

    response = client.get(f"/v1/reports?{query}", headers=_auth())

    assert response.status_code == 400
    assert _op_code(response) == OperationCode.VALIDATION_ERROR.value
    assert database.report_ranges == []


def test_csv_format_calls_renderer_and_records_csv_access(monkeypatch):
    client, database = _make_client()
    rendered = []
    access_records = []

    def render(summary):
        rendered.append(summary)
        return "section,bucket,count\n"

    monkeypatch.setattr(app_module, "render_report_csv", render)
    monkeypatch.setattr(
        app_module,
        "record_report_access",
        lambda actor, date_from, date_to, format: access_records.append(
            (actor.account_uuid, date_from, date_to, format)
        ),
    )

    response = client.get(
        "/v1/reports?date_from=2026-01-01&date_to=2026-01-31&format=csv",
        headers=_auth(),
    )

    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert response.headers["Content-Disposition"] == "attachment"
    assert response.get_data(as_text=True) == "section,bucket,count\n"
    assert len(rendered) == 1
    assert rendered[0]["totalContributors"] == 3
    assert database.report_ranges == [(date(2026, 1, 1), date(2026, 1, 31))]
    assert access_records == [
        ("admin-account", date(2026, 1, 1), date(2026, 1, 31), "csv")
    ]


def test_raw_small_breakdown_counts_are_suppressed_in_json_response_and_csv(monkeypatch):
    rows = [
        {"dimension": "status", "bucket": bucket, "observationCount": count}
        for bucket, count in (
            ("pending", 0),
            ("claimed", 1),
            ("needs_changes", 2),
            ("approved", 4),
            ("rejected", 5),
            ("withdrawn", "6"),
        )
    ]
    rows.extend(
        {"dimension": "category", "bucket": bucket, "observationCount": count}
        for bucket, count in (
            ("bird", 0),
            ("mammal", 1),
            ("reptile", 2),
            ("amphibian", 3),
            ("insect", 4),
            ("other", 5),
        )
    )
    rows.extend(
        [
            {"dimension": "month", "bucket": "2026-01", "observationCount": 4},
            {"dimension": "month", "bucket": "2026-02", "observationCount": 5},
            {"dimension": "total", "bucket": "contributors", "observationCount": 3},
        ]
    )

    client, database = _make_client(rows)
    monkeypatch.setattr(app_module, "record_report_access", lambda *args: None)
    query = "date_from=2026-01-01&date_to=2026-02-28"
    json_response = client.get(f"/v1/reports?{query}", headers=_auth())
    assert json_response.status_code == 200
    json_body = json_response.get_json()
    assert json_body["feedback"]["opCode"] == OperationCode.REPORT_GENERATED.value
    summary = json_body["data"]
    assert summary["totalContributors"] == 3
    assert summary["byStatus"] == {
        "pending": "<5", "claimed": "<5", "needs_changes": "<5",
        "approved": "<5", "rejected": 5, "withdrawn": 6,
    }
    assert summary["byCategory"] == {
        "bird": "<5", "mammal": "<5", "reptile": "<5",
        "amphibian": "<5", "insect": "<5", "other": 5,
    }
    assert summary["byMonth"] == [
        {"month": "2026-01", "count": "<5"},
        {"month": "2026-02", "count": 5},
    ]

    csv_response = client.get(f"/v1/reports?{query}&format=csv", headers=_auth())
    assert csv_response.status_code == 200
    assert csv_response.mimetype == "text/csv"
    csv_rows = list(csv.reader(StringIO(csv_response.get_data(as_text=True))))
    assert ["status", "pending", "<5"] in csv_rows
    assert ["status", "approved", "<5"] in csv_rows
    assert ["status", "rejected", "5"] in csv_rows
    assert ["category", "insect", "<5"] in csv_rows
    assert ["category", "other", "5"] in csv_rows
    assert ["month", "2026-01", "<5"] in csv_rows
    assert ["month", "2026-02", "5"] in csv_rows
    assert database.report_ranges == [
        (date(2026, 1, 1), date(2026, 2, 28)),
        (date(2026, 1, 1), date(2026, 2, 28)),
    ]
