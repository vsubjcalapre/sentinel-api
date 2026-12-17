from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Literal, TypedDict

from sentinel_api.database import DatabaseError, SupabaseDatabase
from sentinel_api.errors import ValidationError

ObservationStatus = Literal[
    "pending", "claimed", "needs_changes", "approved", "rejected", "withdrawn"
]
TaxonCategory = Literal["bird", "mammal", "reptile", "amphibian", "insect", "other"]
ThresholdedCount = int | Literal["<5"]
ReportFormat = Literal["json", "csv"]

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])\Z")
_STATUSES: tuple[ObservationStatus, ...] = (
    "pending",
    "claimed",
    "needs_changes",
    "approved",
    "rejected",
    "withdrawn",
)
_CATEGORIES: tuple[TaxonCategory, ...] = (
    "bird",
    "mammal",
    "reptile",
    "amphibian",
    "insect",
    "other",
)


class ReportMonth(TypedDict):
    month: str
    count: ThresholdedCount


class ReportSummary(TypedDict):
    dateFrom: str
    dateTo: str
    totalContributors: int
    byStatus: dict[ObservationStatus, ThresholdedCount]
    byCategory: dict[TaxonCategory, ThresholdedCount]
    byMonth: list[ReportMonth]


def parse_report_query(
    args: Mapping[str, str],
) -> tuple[date, date, ReportFormat]:
    date_from = _parse_required_date(args.get("date_from"), "date_from")
    date_to = _parse_required_date(args.get("date_to"), "date_to")
    if date_from > date_to:
        raise ValidationError("date_from must not be after date_to")

    raw_format = args.get("format")
    if raw_format is None or raw_format == "json":
        report_format: ReportFormat = "json"
    elif raw_format == "csv":
        report_format = "csv"
    else:
        raise ValidationError("format must be json or csv")
    return date_from, date_to, report_format


def get_report(
    database: SupabaseDatabase,
    date_from: date,
    date_to: date,
) -> ReportSummary:
    rows = database.report_observation_counts(date_from, date_to)
    return build_report_summary(rows, date_from, date_to)


def build_report_summary(
    rows: Sequence[Mapping[str, object]],
    date_from: date,
    date_to: date,
) -> ReportSummary:
    by_status: dict[ObservationStatus, ThresholdedCount] = {
        status: "<5" for status in _STATUSES
    }
    by_category: dict[TaxonCategory, ThresholdedCount] = {
        category: "<5" for category in _CATEGORIES
    }
    by_month: dict[str, ThresholdedCount] = {}
    seen_statuses: set[str] = set()
    seen_categories: set[str] = set()
    total_contributors: int | None = None

    for row in rows:
        dimension = row.get("dimension")
        bucket = row.get("bucket")
        count = row.get("observationCount")
        if not isinstance(bucket, str):
            raise DatabaseError("Supabase returned an invalid report response")

        if dimension == "status":
            if bucket not in by_status or bucket in seen_statuses:
                raise DatabaseError(
                    "Supabase returned an invalid or duplicate report bucket"
                )
            seen_statuses.add(bucket)
            by_status[bucket] = _parse_count(count, allow_suppression=True)
        elif dimension == "category":
            if bucket not in by_category or bucket in seen_categories:
                raise DatabaseError(
                    "Supabase returned an invalid or duplicate report bucket"
                )
            seen_categories.add(bucket)
            by_category[bucket] = _parse_count(count, allow_suppression=True)
        elif dimension == "month" and _MONTH.fullmatch(bucket):
            if bucket in by_month:
                raise DatabaseError("Supabase returned duplicate report buckets")
            by_month[bucket] = _parse_count(count, allow_suppression=True)
        elif dimension == "total" and bucket == "contributors":
            if total_contributors is not None:
                raise DatabaseError("Supabase returned duplicate report totals")
            parsed_total = _parse_count(count, allow_suppression=False)
            if isinstance(parsed_total, str):
                raise DatabaseError("Supabase returned a suppressed contributor total")
            total_contributors = parsed_total
        else:
            raise DatabaseError("Supabase returned an invalid report response")

    if total_contributors is None:
        raise DatabaseError("Supabase returned an incomplete report response")

    return {
        "dateFrom": date_from.isoformat(),
        "dateTo": date_to.isoformat(),
        "totalContributors": total_contributors,
        "byStatus": by_status,
        "byCategory": by_category,
        "byMonth": [
            {"month": month, "count": by_month[month]} for month in sorted(by_month)
        ],
    }


def _parse_required_date(raw: str | None, name: str) -> date:
    if raw is None or _ISO_DATE.fullmatch(raw) is None:
        raise ValidationError(f"{name} must be a valid YYYY-MM-DD date")
    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise ValidationError(f"{name} must be a valid YYYY-MM-DD date") from error


def _parse_count(value: object, *, allow_suppression: bool) -> ThresholdedCount:
    if value == "<5" and allow_suppression:
        return "<5"
    if isinstance(value, bool):
        raise DatabaseError("Supabase returned an invalid report count")
    if isinstance(value, int) and value >= 0:
        return "<5" if allow_suppression and value < 5 else value
    if isinstance(value, str) and value.isdecimal():
        parsed = int(value)
        return "<5" if allow_suppression and parsed < 5 else parsed
    raise DatabaseError("Supabase returned an invalid report count")
