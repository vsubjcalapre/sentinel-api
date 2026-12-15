from __future__ import annotations

from datetime import date
from typing import Literal

from sentinel_api.auth import AuthenticatedUser


def record_report_access(
    actor: AuthenticatedUser,
    date_from: date,
    date_to: date,
    format: Literal["json", "csv"],
) -> None:
    raise NotImplementedError("Report Audit Log implementation is owned by Person 2.")
