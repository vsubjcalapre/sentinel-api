from __future__ import annotations

from sentinel_api.reports import ReportSummary


def render_report_csv(summary: ReportSummary) -> str:
    raise NotImplementedError("CSV rendering is owned by Person 2.")
