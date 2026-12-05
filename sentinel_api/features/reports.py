from __future__ import annotations

import csv
import io
from datetime import date

from flask import Blueprint, request
from werkzeug.exceptions import BadRequest

from sentinel_api.auth import require_roles
from sentinel_api.features.common import database, success
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import ADMIN

blueprint = Blueprint("reports", __name__, url_prefix="/api/reports")


def _date_range() -> tuple[str, str]:
    try:
        start = date.fromisoformat(request.args.get("from", ""))
        end = date.fromisoformat(request.args.get("to", ""))
    except ValueError as error:
        raise BadRequest("from and to must be ISO-8601 dates.") from error
    if start > end:
        raise BadRequest("from must not be later than to.")
    if (end - start).days > 366:
        raise BadRequest("The report date range must not exceed 366 days.")
    return start.isoformat(), end.isoformat()


def _report_rows() -> list[dict[str, object]]:
    start, end = _date_range()
    result = database().call_rpc(
        "report_observation_counts",
        {"p_from": start, "p_to": end},
    )
    if not isinstance(result, list) or not all(
        isinstance(row, dict) for row in result
    ):
        raise RuntimeError("The report database function returned an invalid result.")
    return result


@blueprint.get("")
@require_roles(ADMIN)
def report():
    return success({"rows": _report_rows()}, OperationCode.REPORTS_READY)


@blueprint.get("/csv")
@require_roles(ADMIN)
def report_csv():
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("dimension", "bucket", "observation_count"))
    for row in _report_rows():
        writer.writerow(
            (row.get("dimension", ""), row.get("bucket", ""), row.get("observation_count", ""))
        )
    return success(
        {
            "filename": "sentinel-observation-report.csv",
            "content_type": "text/csv; charset=utf-8",
            "content": output.getvalue(),
        },
        OperationCode.REPORTS_READY,
    )
