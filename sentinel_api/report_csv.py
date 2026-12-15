from __future__ import annotations

import csv
from io import StringIO

from sentinel_api.reports import ReportSummary


def render_report_csv(summary: ReportSummary) -> str:
    """Render the complete report summary as a flat, spreadsheet-friendly CSV."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("section", "key", "value"))
    writer.writerow(("date_range", "date_from", summary["dateFrom"]))
    writer.writerow(("date_range", "date_to", summary["dateTo"]))
    writer.writerow(("contributors", "total", summary["totalContributors"]))

    for status, count in summary["byStatus"].items():
        writer.writerow(("status", status, count))
    for category, count in summary["byCategory"].items():
        writer.writerow(("category", category, count))
    for month in summary.get("byMonth", []):
        writer.writerow(("month", month["month"], month["count"]))

    return output.getvalue()
