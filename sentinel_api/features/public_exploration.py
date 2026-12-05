from __future__ import annotations

from datetime import date, datetime, timezone

from flask import Blueprint, request
from werkzeug.exceptions import BadRequest

from sentinel_api.errors import ResourceNotFound
from sentinel_api.features.common import (
    database,
    pagination,
    parse_uuid,
    success,
)
from sentinel_api.operation_codes import OperationCode

blueprint = Blueprint("public_exploration", __name__, url_prefix="/api")

PUBLIC_OBSERVATION_COLUMNS = (
    "uuid,taxon_uuid,wildlife_category,observed_at,description,habitat_notes,"
    "behavior_notes,public_location,location_precision,created_by"
)


def _validate_date(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise BadRequest(f"{field} must be an ISO-8601 date.") from error


def _attributions(rows: list[dict[str, object]]) -> dict[str, str]:
    account_uuids = list(
        {
            row["created_by"]
            for row in rows
            if isinstance(row.get("created_by"), str)
        }
    )
    if not account_uuids:
        return {}
    profiles = database().read_rows(
        "profile",
        filters=(("in_", "uuid", account_uuids), ("is_", "archived_at", "null")),
        limit=100,
        columns="uuid,display_name,public_attribution_enabled",
    )
    names: dict[str, str] = {}
    for profile in profiles:
        account_uuid = profile.get("uuid")
        if not isinstance(account_uuid, str):
            continue
        if profile.get("public_attribution_enabled") is True:
            name = profile.get("display_name")
            names[account_uuid] = (
                name if isinstance(name, str) and name.strip() else "Anonymous Contributor"
            )
        else:
            names[account_uuid] = "Anonymous Contributor"
    return names


def _public_observation(
    row: dict[str, object],
    names: dict[str, str],
) -> dict[str, object]:
    account_uuid = row.get("created_by")
    result = {
        key: value
        for key, value in row.items()
        if key in {
            "uuid",
            "taxon_uuid",
            "wildlife_category",
            "observed_at",
            "description",
            "habitat_notes",
            "behavior_notes",
            "public_location",
            "location_precision",
        }
    }
    if isinstance(result.get("observed_at"), str):
        result["observed_at"] = result["observed_at"][:10]
    result["attribution"] = (
        names.get(account_uuid, "Anonymous Contributor")
        if isinstance(account_uuid, str)
        else "Anonymous Contributor"
    )
    return result


@blueprint.get("/privacy-notice")
def privacy_notice():
    rows = database().read_rows(
        "privacy_notice",
        filters=(("lte", "effective_at", datetime.now(timezone.utc).isoformat()),),
        order_by="effective_at",
        ascending=False,
        limit=1,
        columns="uuid,version,url,effective_at",
    )
    return success(rows[0] if rows else None, OperationCode.PUBLIC_DATA_READY)


@blueprint.get("/taxa")
def taxa():
    limit, offset = pagination()
    rows = database().read_rows(
        "taxon",
        filters=(("is_", "archived_at", "null"),),
        order_by="common_name",
        offset=offset,
        limit=limit,
        columns=(
            "uuid,common_name,scientific_name,category,taxonomic_rank,"
            "is_sensitive_default,reference_source"
        ),
    )
    return success({"rows": rows, "limit": limit, "offset": offset}, OperationCode.TAXA_READY)


@blueprint.get("/observations")
def observations():
    limit, offset = pagination()
    filters: list[tuple[str, str, object]] = [
        ("eq", "status", "approved"),
        ("is_", "archived_at", "null"),
    ]
    category = request.args.get("category")
    if category:
        if category not in {"bird", "mammal", "reptile", "amphibian", "insect", "other"}:
            raise BadRequest("category is not supported.")
        filters.append(("eq", "wildlife_category", category))
    date_from = _validate_date(request.args.get("from"), "from")
    date_to = _validate_date(request.args.get("to"), "to")
    if date_from and date_to and date_from > date_to:
        raise BadRequest("from must not be later than to.")
    if date_from:
        filters.append(("gte", "observed_at", date_from))
    if date_to:
        filters.append(("lt", "observed_at", date_to + "T23:59:59.999999Z"))
    rows = database().read_rows(
        "observation",
        filters=filters,
        order_by="observed_at",
        ascending=False,
        offset=offset,
        limit=limit,
        columns=PUBLIC_OBSERVATION_COLUMNS,
    )
    names = _attributions(rows)
    return success(
        {
            "rows": [_public_observation(row, names) for row in rows],
            "limit": limit,
            "offset": offset,
        },
        OperationCode.OBSERVATION_LISTED,
    )


@blueprint.get("/observations/<observation_uuid>")
def observation_detail(observation_uuid: str):
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    rows = database().read_rows(
        "observation",
        filters=(
            ("eq", "uuid", row_uuid),
            ("eq", "status", "approved"),
            ("is_", "archived_at", "null"),
        ),
        limit=1,
        columns=PUBLIC_OBSERVATION_COLUMNS,
    )
    if not rows:
        raise ResourceNotFound
    names = _attributions(rows)
    return success(
        _public_observation(rows[0], names),
        OperationCode.OBSERVATION_LISTED,
    )
