from __future__ import annotations

import csv
from io import StringIO

from sentinel_api.report_csv import render_report_csv
from sentinel_api.reports import ReportSummary


def _summary() -> ReportSummary:
    return {
        "dateFrom": "2026-01-01",
        "dateTo": "2026-03-31",
        "totalContributors": 12,
        "byStatus": {
            "pending": "<5",
            "claimed": 5,
            "needs_changes": 6,
            "approved": 7,
            "rejected": 8,
            "withdrawn": 9,
        },
        "byCategory": {
            "bird": 10,
            "mammal": "<5",
            "reptile": 12,
            "amphibian": 13,
            "insect": 14,
            "other": 15,
        },
        "byMonth": [
            {"month": "2026-01", "count": "<5"},
            {"month": "2026-02", "count": 5},
            {"month": "2026-03", "count": 6},
        ],
    }


def test_csv_contains_range_total_complete_breakdowns_and_suppression():
    output = render_report_csv(_summary())
    rows = list(csv.reader(StringIO(output)))

    assert rows[0] == ["section", "key", "value"]
    assert ["date_range", "date_from", "2026-01-01"] in rows
    assert ["date_range", "date_to", "2026-03-31"] in rows
    assert ["contributors", "total", "12"] in rows
    assert {row[1] for row in rows if row[0] == "status"} == {
        "pending", "claimed", "needs_changes", "approved", "rejected", "withdrawn"
    }
    assert {row[1] for row in rows if row[0] == "category"} == {
        "bird", "mammal", "reptile", "amphibian", "insect", "other"
    }
    assert [row for row in rows if row[0] == "month"] == [
        ["month", "2026-01", "<5"],
        ["month", "2026-02", "5"],
        ["month", "2026-03", "6"],
    ]
    assert ["status", "pending", "<5"] in rows
    assert ["category", "mammal", "<5"] in rows
    assert output.endswith("\r\n")


def test_csv_handles_an_empty_or_missing_monthly_breakdown():
    summary = _summary()
    summary["byMonth"] = []
    assert not any(row[0] == "month" for row in csv.reader(StringIO(render_report_csv(summary))))

    missing_months = _summary()
    del missing_months["byMonth"]
    assert not any(
        row[0] == "month"
        for row in csv.reader(StringIO(render_report_csv(missing_months)))
    )


def test_csv_escapes_special_characters_and_returns_csv_text_only():
    summary = _summary()
    summary["dateFrom"] = '2026-01-01,"start"'

    output = render_report_csv(summary)
    rows = list(csv.reader(StringIO(output)))

    assert ["date_range", "date_from", '2026-01-01,"start"'] in rows
    assert output.startswith("section,key,value\r\n")
    assert not output.lstrip().startswith("{")
