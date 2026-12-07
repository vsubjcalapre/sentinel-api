from __future__ import annotations

import re
import struct
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID

from sentinel_api.database import DatabaseError, MAX_PAGE_SIZE, QueryFilter
from sentinel_api.errors import ValidationError
from sentinel_api.translation import WILDLIFE_CATEGORIES

DEFAULT_TAXA_LIMIT = 100
DEFAULT_OBSERVATIONS_LIMIT = 50
PUBLIC_LICENSE = "CC BY-NC 4.0"
ANONYMOUS_ATTRIBUTION = "Anonymous Contributor"
GRID_PRECISION_KM = 5

_MANILA_TZ = timezone(timedelta(hours=8))
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_MAX_MEDIA_PAGES = 10

_TAXON_SELECT_COLUMNS: tuple[str, ...] = (
    "uuid",
    "commonName",
    "scientificName",
    "category",
    "isSensitiveDefault",
)

_OBSERVATION_LIST_COLUMNS: tuple[str, ...] = (
    "uuid",
    "taxonUuid",
    "wildlifeCategory",
    "observedAt",
    "publicLocation",
    "locationPrecision",
    "createdBy",
)

_OBSERVATION_DETAIL_COLUMNS: tuple[str, ...] = (
    *_OBSERVATION_LIST_COLUMNS,
    "description",
    "habitatNotes",
    "behaviorNotes",
)

_PROFILE_ATTRIBUTION_COLUMNS: tuple[str, ...] = (
    "uuid",
    "displayName",
    "publicAttributionEnabled",
    "archivedAt",
)

_MEDIA_PUBLIC_COLUMNS: tuple[str, ...] = (
    "uuid",
    "observationUuid",
    "storagePath",
    "exifStrippedAt",
    "createdAt",
)


def parse_pagination(
    args: Mapping[str, str],
    *,
    default_limit: int,
    max_limit: int = MAX_PAGE_SIZE,
) -> tuple[int, int]:
    limit = _parse_int_param(args.get("limit"), default=default_limit, minimum=1, maximum=max_limit)
    offset = _parse_int_param(args.get("offset"), default=0, minimum=0, maximum=None)
    return limit, offset


def parse_observation_filters(
    args: Mapping[str, str],
) -> tuple[str | None, date | None, date | None]:
    raw_category = args.get("category")
    category: str | None = None
    if raw_category is not None and raw_category != "":
        if raw_category not in WILDLIFE_CATEGORIES:
            raise ValidationError("invalid wildlife category")
        category = raw_category

    date_from = _parse_iso_date(args.get("date_from"))
    date_to = _parse_iso_date(args.get("date_to"))
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError("date_from must not be after date_to")
    return category, date_from, date_to


def _parse_int_param(
    raw: str | None,
    *,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise ValidationError("invalid integer parameter") from error
    if value < minimum or (maximum is not None and value > maximum):
        raise ValidationError("integer parameter out of bounds")
    return value


def _parse_iso_date(raw: str | None) -> date | None:
    if raw is None or raw == "":
        return None
    if _ISO_DATE_RE.fullmatch(raw) is None:
        raise ValidationError("invalid ISO date")
    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise ValidationError("invalid ISO date") from error


def project_taxon_summary(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "id": row["uuid"],
        "commonName": row["commonName"],
        "scientificName": row.get("scientificName"),
        "category": row["category"],
        "sensitiveByDefault": bool(row.get("isSensitiveDefault", False)),
    }


def list_public_taxa(
    db: Any,
    *,
    limit: int = DEFAULT_TAXA_LIMIT,
    offset: int = 0,
) -> list[dict[str, object]]:
    rows = db.list_page(
        "taxon",
        filters=[QueryFilter(column="archivedAt", operator="is", value=None)],
        columns=_TAXON_SELECT_COLUMNS,
        order_by="commonName",
        descending=False,
        offset=offset,
        limit=limit,
    )
    return [project_taxon_summary(row) for row in rows]


def list_public_observations(
    db: Any,
    storage: Any,
    *,
    category: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = DEFAULT_OBSERVATIONS_LIMIT,
    offset: int = 0,
) -> list[dict[str, object]]:
    filters: list[QueryFilter] = [
        QueryFilter(column="status", operator="eq", value="approved"),
        QueryFilter(column="archivedAt", operator="is", value=None),
    ]
    if category is not None:
        filters.append(QueryFilter(column="wildlifeCategory", operator="eq", value=category))
    if date_from is not None:
        start_utc = datetime.combine(date_from, time.min, tzinfo=_MANILA_TZ).astimezone(
            timezone.utc
        )
        filters.append(QueryFilter(column="observedAt", operator="gte", value=start_utc.isoformat()))
    if date_to is not None:
        end_exclusive_utc = datetime.combine(
            date_to + timedelta(days=1), time.min, tzinfo=_MANILA_TZ
        ).astimezone(timezone.utc)
        filters.append(
            QueryFilter(column="observedAt", operator="lt", value=end_exclusive_utc.isoformat())
        )

    obs_rows = db.list_page(
        "observation",
        filters=filters,
        columns=_OBSERVATION_LIST_COLUMNS,
        order_by=[("observedAt", True), ("uuid", True)],
        offset=offset,
        limit=limit,
    )
    if not obs_rows:
        return []

    taxa_by_uuid = _load_taxa_by_uuid(db, obs_rows)
    profiles_by_uuid = _load_profiles_by_uuid(db, obs_rows)
    media_by_obs = _load_stripped_media_by_observation(db, obs_rows)

    thumbnail_candidates: list[tuple[str, object]] = []
    for obs in obs_rows:
        obs_uuid = obs["uuid"]
        media_list = media_by_obs.get(str(obs_uuid), [])
        if media_list:
            first = media_list[0]
            thumbnail_candidates.append((str(first["storagePath"]), first["exifStrippedAt"]))

    signed_by_path = (
        storage.create_signed_read_urls(thumbnail_candidates)
        if thumbnail_candidates
        else {}
    )

    projected: list[dict[str, object]] = []
    for obs in obs_rows:
        obs_uuid = str(obs["uuid"])
        media_list = media_by_obs.get(obs_uuid, [])
        thumbnail_url: str | None = None
        if media_list:
            thumbnail_url = signed_by_path.get(str(media_list[0]["storagePath"]))
        projected.append(
            _project_public_observation(
                obs,
                taxa_by_uuid=taxa_by_uuid,
                profiles_by_uuid=profiles_by_uuid,
                thumbnail_url=thumbnail_url,
            )
        )
    return projected


def get_public_observation_detail(
    db: Any,
    storage: Any,
    observation_uuid: str,
) -> dict[str, object] | None:
    try:
        canonical_uuid = str(UUID(observation_uuid))
    except (ValueError, AttributeError):
        return None

    obs = db.get_one(
        "observation",
        filters=[
            QueryFilter(column="uuid", operator="eq", value=canonical_uuid),
            QueryFilter(column="status", operator="eq", value="approved"),
            QueryFilter(column="archivedAt", operator="is", value=None),
        ],
        columns=_OBSERVATION_DETAIL_COLUMNS,
    )
    if obs is None:
        return None

    taxa_by_uuid = _load_taxa_by_uuid(db, [obs])
    profiles_by_uuid = _load_profiles_by_uuid(db, [obs])
    media_by_obs = _load_stripped_media_by_observation(db, [obs])
    media_list = media_by_obs.get(str(obs["uuid"]), [])

    sign_items = [
        (str(item["storagePath"]), item["exifStrippedAt"])
        for item in media_list[:MAX_PAGE_SIZE]
    ]
    signed_by_path = storage.create_signed_read_urls(sign_items) if sign_items else {}
    photo_urls = [
        signed_by_path[str(item["storagePath"])]
        for item in media_list[:MAX_PAGE_SIZE]
        if str(item["storagePath"]) in signed_by_path
    ]
    thumbnail_url = photo_urls[0] if photo_urls else None

    detail = _project_public_observation(
        obs,
        taxa_by_uuid=taxa_by_uuid,
        profiles_by_uuid=profiles_by_uuid,
        thumbnail_url=thumbnail_url,
    )
    detail["description"] = obs.get("description")
    detail["habitatNotes"] = obs.get("habitatNotes")
    detail["behaviorNotes"] = obs.get("behaviorNotes")
    detail["photoUrls"] = photo_urls
    return detail


def _load_taxa_by_uuid(
    db: Any,
    obs_rows: Sequence[Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    taxon_uuids = sorted({str(row["taxonUuid"]) for row in obs_rows if row.get("taxonUuid")})
    if not taxon_uuids:
        return {}
    taxa = db.list_page(
        "taxon",
        filters=[QueryFilter(column="uuid", operator="in", value=taxon_uuids)],
        columns=_TAXON_SELECT_COLUMNS,
        offset=0,
        limit=MAX_PAGE_SIZE,
    )
    return {str(row["uuid"]): project_taxon_summary(row) for row in taxa}


def _load_profiles_by_uuid(
    db: Any,
    obs_rows: Sequence[Mapping[str, object]],
) -> dict[str, Mapping[str, object]]:
    creator_uuids = sorted({str(row["createdBy"]) for row in obs_rows if row.get("createdBy")})
    if not creator_uuids:
        return {}
    profiles = db.list_page(
        "profile",
        filters=[QueryFilter(column="uuid", operator="in", value=creator_uuids)],
        columns=_PROFILE_ATTRIBUTION_COLUMNS,
        offset=0,
        limit=MAX_PAGE_SIZE,
    )
    return {str(row["uuid"]): row for row in profiles}


def _load_stripped_media_by_observation(
    db: Any,
    obs_rows: Sequence[Mapping[str, object]],
) -> dict[str, list[dict[str, object]]]:
    obs_uuids = sorted({str(row["uuid"]) for row in obs_rows})
    if not obs_uuids:
        return {}

    grouped: dict[str, list[dict[str, object]]] = {}
    for page_index in range(_MAX_MEDIA_PAGES):
        chunk = db.list_page(
            "observation_media",
            filters=[
                QueryFilter(column="observationUuid", operator="in", value=obs_uuids),
                QueryFilter(column="archivedAt", operator="is", value=None),
                QueryFilter(column="exifStrippedAt", operator="is_not", value=None),
            ],
            columns=_MEDIA_PUBLIC_COLUMNS,
            order_by=[("createdAt", False), ("uuid", False)],
            offset=page_index * MAX_PAGE_SIZE,
            limit=MAX_PAGE_SIZE,
        )
        for row in chunk:
            if not _is_exif_stripped(row.get("exifStrippedAt")):
                continue
            obs_uuid = str(row["observationUuid"])
            grouped.setdefault(obs_uuid, []).append(dict(row))
        if len(chunk) < MAX_PAGE_SIZE:
            break

    for media_list in grouped.values():
        media_list.sort(key=lambda item: (str(item.get("createdAt") or ""), str(item.get("uuid") or "")))
    return grouped


def _is_exif_stripped(value: object) -> bool:
    if isinstance(value, datetime):
        return True
    return isinstance(value, str) and bool(value.strip())


def _project_public_observation(
    obs: Mapping[str, object],
    *,
    taxa_by_uuid: Mapping[str, dict[str, object]],
    profiles_by_uuid: Mapping[str, Mapping[str, object]],
    thumbnail_url: str | None,
) -> dict[str, object]:
    taxon_uuid = obs.get("taxonUuid")
    if not isinstance(taxon_uuid, str) or taxon_uuid not in taxa_by_uuid:
        raise DatabaseError("Approved observation is missing its confirmed Taxon")

    is_grid_masked = obs.get("locationPrecision") == "grid_5km"
    latitude, longitude = _parse_point(obs.get("publicLocation"))

    return {
        "id": obs["uuid"],
        "taxon": taxa_by_uuid[taxon_uuid],
        "observedOn": _to_manila_date(obs.get("observedAt")),
        "publicLocation": {
            "latitude": latitude,
            "longitude": longitude,
            "isGridMasked": is_grid_masked,
            "gridPrecisionKm": GRID_PRECISION_KM if is_grid_masked else None,
        },
        "isSensitive": is_grid_masked,
        "attribution": _resolve_attribution(obs.get("createdBy"), profiles_by_uuid),
        "license": PUBLIC_LICENSE,
        "thumbnailUrl": thumbnail_url,
    }


def _resolve_attribution(
    created_by: object,
    profiles_by_uuid: Mapping[str, Mapping[str, object]],
) -> str:
    if not isinstance(created_by, str) or not created_by:
        return ANONYMOUS_ATTRIBUTION
    profile = profiles_by_uuid.get(created_by)
    if profile is None:
        return ANONYMOUS_ATTRIBUTION
    if profile.get("archivedAt") is not None:
        return ANONYMOUS_ATTRIBUTION
    if not bool(profile.get("publicAttributionEnabled")):
        return ANONYMOUS_ATTRIBUTION
    display_name = profile.get("displayName")
    if not isinstance(display_name, str) or not display_name.strip():
        return ANONYMOUS_ATTRIBUTION
    return display_name.strip()


def _to_manila_date(value: object) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(_MANILA_TZ).date().isoformat()
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as error:
            raise DatabaseError("Invalid observed_at timestamp") from error
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_MANILA_TZ).date().isoformat()
    raise DatabaseError("Missing observed_at timestamp")


def _parse_point(value: object) -> tuple[float, float]:
    if isinstance(value, Mapping):
        coords = value.get("coordinates")
        if (
            value.get("type") == "Point"
            and isinstance(coords, Sequence)
            and len(coords) >= 2
            and isinstance(coords[0], (int, float))
            and isinstance(coords[1], (int, float))
            and not isinstance(coords[0], bool)
            and not isinstance(coords[1], bool)
        ):
            return float(coords[1]), float(coords[0])
        raise DatabaseError("Invalid GeoJSON public_location")

    if isinstance(value, str) and value.strip():
        return _parse_ewkb_point(value.strip())

    raise DatabaseError("Missing or invalid public_location")


def _parse_ewkb_point(hex_wkb: str) -> tuple[float, float]:
    try:
        raw = bytes.fromhex(hex_wkb)
    except ValueError as error:
        raise DatabaseError("Invalid EWKB public_location") from error
    if len(raw) < 21:
        raise DatabaseError("Truncated EWKB public_location")

    byte_order = raw[0]
    if byte_order == 1:
        endian = "<"
    elif byte_order == 0:
        endian = ">"
    else:
        raise DatabaseError("Invalid EWKB byte order")

    geom_type = struct.unpack(f"{endian}I", raw[1:5])[0]
    has_srid = bool(geom_type & 0x20000000)
    base_type = geom_type & 0xFF
    if base_type != 1:
        raise DatabaseError("EWKB public_location is not a Point")

    offset = 9 if has_srid else 5
    if len(raw) < offset + 16:
        raise DatabaseError("Truncated EWKB Point coordinates")
    lng, lat = struct.unpack(f"{endian}2d", raw[offset : offset + 16])
    return float(lat), float(lng)
