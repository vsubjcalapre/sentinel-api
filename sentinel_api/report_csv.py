from __future__ import annotations

import csv
import io

from sentinel_api.reports import ReportSummary


def render_report_csv(summary: ReportSummary) -> str:
    """Render an Administrator report summary as CSV while preserving `<5` suppression."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["section", "bucket", "count"])
    writer.writerow(["range", "date_from", summary["dateFrom"]])
    writer.writerow(["range", "date_to", summary["dateTo"]])
    writer.writerow(["total", "contributors", summary["totalContributors"]])

    for status, count in summary["byStatus"].items():
        writer.writerow(["status", status, count])
    for category, count in summary["byCategory"].items():
        writer.writerow(["category", category, count])
    for month_entry in summary["byMonth"]:
        writer.writerow(["month", month_entry["month"], month_entry["count"]])

    return buffer.getvalue()
