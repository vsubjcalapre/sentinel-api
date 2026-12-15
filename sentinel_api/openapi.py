from __future__ import annotations

from sentinel_api.ai_analysis import AI_ANALYSIS_TYPE_SPECIES, AI_DISCLAIMER
from sentinel_api.database import MAX_PAGE_SIZE
from sentinel_api.media import ALLOWED_FILE_TYPES, MAX_FILE_SIZE
from sentinel_api.operation_codes import OperationCode
from sentinel_api.profile import DISPLAY_NAME_MAX_LENGTH, AttributionPreference
from sentinel_api.review import (
    DEFAULT_REVIEW_QUEUE_LIMIT,
    QUEUE_STATUSES,
    REASON_MAX_LENGTH,
)
from sentinel_api.translation import OBSERVATION_STATUS_DB_TO_API
from sentinel_api.public_exploration import (
    DEFAULT_OBSERVATIONS_LIMIT,
    DEFAULT_TAXA_LIMIT,
    GRID_PRECISION_KM,
    PUBLIC_LICENSE,
)
from sentinel_api.observations import DEFAULT_MY_OBSERVATIONS_LIMIT
from sentinel_api.translation import WILDLIFE_CATEGORIES

OPENAPI_VERSION = "3.1.0"
API_TITLE = "BioMap Leyte API"
API_VERSION = "1.4.0"


def _envelope_schema(data_schema: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["data", "feedback"],
        "properties": {
            "data": data_schema,
            "feedback": {
                "$ref": "#/components/schemas/Feedback",
            },
        },
    }


def _error_response(description: str) -> dict[str, object]:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/ErrorResponse"},
            }
        },
    }


_CONSENT_REQUIRED_DESCRIPTION = (
    "Current Contributor Consent is required (CONSENT_REQUIRED). Not retryable: "
    "show the consent screen, record Consent with POST /v1/me/consent, then retry."
)


def _json_body(schema_ref: str) -> dict[str, object]:
    return {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


def _ok_response(description: str, schema_ref: str) -> dict[str, object]:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


_DISPLAY_NAME_SCHEMA: dict[str, object] = {
    "type": "string",
    "minLength": 1,
    "maxLength": DISPLAY_NAME_MAX_LENGTH,
    "description": "Trimmed; control characters are refused.",
}


_REVIEWER_FORBIDDEN_DESCRIPTION = "Only Reviewers and Administrators may use this route (FORBIDDEN)."
_REVIEW_UUID_PARAMETER: dict[str, object] = {
    "name": "uuid",
    "in": "path",
    "required": True,
    "schema": {"type": "string", "format": "uuid"},
}


def _review_action(
    operation_id: str,
    summary: str,
    description: str,
    success: str,
    *,
    request_schema: str | None = None,
    response_schema: str = "#/components/schemas/ReviewActionResultResponse",
    extra_errors: dict[str, str] | None = None,
) -> dict[str, object]:
    responses: dict[str, object] = {
        "200": _ok_response(success, response_schema),
        "400": _error_response("One or more request fields are invalid (VALIDATION_ERROR)."),
        "401": _error_response("Authentication is required."),
        "403": _error_response(
            _REVIEWER_FORBIDDEN_DESCRIPTION + " " + _CONSENT_REQUIRED_DESCRIPTION
        ),
        "404": _error_response("Observation not found."),
    }
    for status, text in (extra_errors or {}).items():
        responses[status] = _error_response(text)
    responses["503"] = _error_response("Database or authentication service unavailable.")
    operation: dict[str, object] = {
        "operationId": operation_id,
        "summary": summary,
        "description": description + " Writes a review event and an Audit Log entry.",
        "tags": ["Reviewer"],
        "security": [{"BearerAuth": []}],
        "parameters": [dict(_REVIEW_UUID_PARAMETER)],
        "responses": dict(sorted(responses.items())),
    }
    if request_schema is not None:
        operation["requestBody"] = _json_body(request_schema)
    return operation


def _pagination_parameters(default_limit: int) -> list[dict[str, object]]:
    return [
        {
            "name": "limit",
            "in": "query",
            "required": False,
            "schema": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_PAGE_SIZE,
                "default": default_limit,
            },
        },
        {
            "name": "offset",
            "in": "query",
            "required": False,
            "schema": {
                "type": "integer",
                "minimum": 0,
                "default": 0,
            },
        },
    ]


_PUBLIC_OBSERVATION_PROPERTIES: dict[str, object] = {
    "id": {"type": "string", "format": "uuid"},
    "taxon": {"$ref": "#/components/schemas/TaxonSummary"},
    "observedOn": {"type": "string", "format": "date"},
    "publicLocation": {"$ref": "#/components/schemas/PublicLocation"},
    "isSensitive": {"type": "boolean"},
    "attribution": {"type": "string"},
    "license": {"type": "string", "const": PUBLIC_LICENSE},
    "thumbnailUrl": {"type": ["string", "null"], "format": "uri"},
}

_PUBLIC_OBSERVATION_DETAIL_PROPERTIES: dict[str, object] = {
    **_PUBLIC_OBSERVATION_PROPERTIES,
    "description": {"type": ["string", "null"]},
    "habitatNotes": {"type": ["string", "null"]},
    "behaviorNotes": {"type": ["string", "null"]},
    "photoUrls": {
        "type": "array",
        "items": {"type": "string", "format": "uri"},
    },
}


_REASON_SCHEMA: dict[str, object] = {
    "type": "string",
    "minLength": 1,
    "maxLength": REASON_MAX_LENGTH,
    "description": "Trimmed; control characters and line breaks are refused. Shown to the Contributor.",
}

_REVIEW_OBSERVATION_PROPERTIES: dict[str, object] = {
    "id": {"type": "string", "format": "uuid"},
    "status": {"$ref": "#/components/schemas/ObservationStatus"},
    "taxon": {
        "oneOf": [{"$ref": "#/components/schemas/TaxonSummary"}, {"type": "null"}]
    },
    "claimedName": {"type": ["string", "null"]},
    "claimedScientificName": {"type": ["string", "null"]},
    "wildlifeCategory": {"$ref": "#/components/schemas/WildlifeCategory"},
    "observedOn": {"type": "string", "format": "date"},
    "observedAt": {"type": "string", "format": "date-time"},
    "submittedAt": {"type": "string", "format": "date-time"},
    "exactLocation": {"$ref": "#/components/schemas/ExactLocation"},
    "locationAccuracyM": {"type": ["number", "null"]},
    "isSensitive": {"type": "boolean"},
    "contributorName": {
        "type": "string",
        "description": "Display name only, or \"Anonymous Contributor\".",
    },
    "isClaimed": {"type": "boolean"},
    "claimedByMe": {"type": "boolean"},
    "isOwn": {"type": "boolean"},
    "thumbnailUrl": {"type": ["string", "null"], "format": "uri"},
}

_REVIEW_OBSERVATION_DETAIL_PROPERTIES: dict[str, object] = {
    **_REVIEW_OBSERVATION_PROPERTIES,
    "description": {"type": ["string", "null"]},
    "habitatNotes": {"type": ["string", "null"]},
    "behaviorNotes": {"type": ["string", "null"]},
    "statusChangedAt": {"type": "string", "format": "date-time"},
    "photoUrls": {"type": "array", "items": {"type": "string", "format": "uri"}},
    "aiAnalysis": {
        "oneOf": [{"$ref": "#/components/schemas/AiAnalysis"}, {"type": "null"}]
    },
    "reviewHistory": {
        "type": "array",
        "items": {"$ref": "#/components/schemas/ReviewEvent"},
    },
}


def build_openapi_spec() -> dict[str, object]:
    """Build the OpenAPI 3.1.0 contract document for registered /v1/* routes."""
    return {
        "openapi": OPENAPI_VERSION,
        "info": {
            "title": API_TITLE,
            "version": API_VERSION,
            "description": (
                "Privacy-first wildlife observation API for BioMap Leyte. "
                "JSON API endpoints return the standard {data, feedback} envelope; "
                "GET /v1/openapi.json returns this raw OpenAPI 3.1.0 document."
            ),
        },
        "paths": {
            "/v1/health": {
                "get": {
                    "operationId": "getHealth",
                    "summary": "Check service health",
                    "tags": ["System"],
                    "responses": {
                        "200": {
                            "description": "Service is healthy.",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/HealthResponse",
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/v1/openapi.json": {
                "get": {
                    "operationId": "getOpenApiSpec",
                    "summary": "Retrieve the OpenAPI 3.1.0 contract document",
                    "tags": ["System"],
                    "responses": {
                        "200": {
                            "description": "Raw OpenAPI 3.1.0 JSON document.",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/v1/reports": {
                "get": {
                    "operationId": "getReports",
                    "summary": "Generate an Administrator report",
                    "description": (
                        "Returns Observation counts by status, category, and month, "
                        "plus the unsuppressed total Contributor count. Breakdown "
                        "counts below five are suppressed as <5 by the database."
                    ),
                    "tags": ["Administrator"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "date_from",
                            "in": "query",
                            "required": True,
                            "description": "Inclusive start date (YYYY-MM-DD, Asia/Manila).",
                            "schema": {"type": "string", "format": "date"},
                        },
                        {
                            "name": "date_to",
                            "in": "query",
                            "required": True,
                            "description": "Inclusive end date (YYYY-MM-DD, Asia/Manila).",
                            "schema": {"type": "string", "format": "date"},
                        },
                        {
                            "name": "format",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "type": "string",
                                "enum": ["json", "csv"],
                                "default": "json",
                            },
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "ReportSummary JSON or CSV attachment.",
                            "headers": {
                                "Content-Disposition": {
                                    "description": "Present for CSV responses; value is attachment.",
                                    "schema": {"type": "string"},
                                }
                            },
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/ReportSummaryResponse"
                                    }
                                },
                                "text/csv": {"schema": {"type": "string"}},
                            },
                        },
                        "400": _error_response(
                            "Invalid or missing report query parameters (VALIDATION_ERROR)."
                        ),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(
                            "Only Administrators may generate reports (FORBIDDEN)."
                        ),
                        "503": _error_response(
                            "Database or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/taxa": {
                "get": {
                    "operationId": "listTaxa",
                    "summary": "List live curated Taxa",
                    "tags": ["Public Exploration"],
                    "parameters": _pagination_parameters(DEFAULT_TAXA_LIMIT),
                    "responses": {
                        "200": {
                            "description": "Live curated Taxa ordered by commonName.",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/TaxaListResponse",
                                    }
                                }
                            },
                        },
                        "400": _error_response("Invalid pagination query parameters."),
                        "503": _error_response("Database temporarily unavailable."),
                    },
                }
            },
            "/v1/observations": {
                "get": {
                    "operationId": "listPublicObservations",
                    "summary": "List approved Observations for Public Visitors",
                    "tags": ["Public Exploration"],
                    "parameters": [
                        {
                            "name": "category",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "$ref": "#/components/schemas/WildlifeCategory",
                            },
                        },
                        {
                            "name": "date_from",
                            "in": "query",
                            "required": False,
                            "description": "Inclusive start date (YYYY-MM-DD, Asia/Manila).",
                            "schema": {"type": "string", "format": "date"},
                        },
                        {
                            "name": "date_to",
                            "in": "query",
                            "required": False,
                            "description": "Inclusive end date (YYYY-MM-DD, Asia/Manila).",
                            "schema": {"type": "string", "format": "date"},
                        },
                        *_pagination_parameters(DEFAULT_OBSERVATIONS_LIMIT),
                    ],
                    "responses": {
                        "200": {
                            "description": "Approved Observations with strict Public Visitor privacy projections.",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PublicObservationListResponse",
                                    }
                                }
                            },
                        },
                        "400": _error_response("Invalid filter or pagination query parameters."),
                        "503": _error_response("Database or Storage temporarily unavailable."),
                    },
                },
                "post": {
                    "operationId": "submitObservation",
                    "summary": "Submit a new Observation or replay an offline Draft",
                    "description": (
                        "Requires authentication and current Contributor Consent. "
                        "A same-owner clientUuid replay returns the existing Observation "
                        "without resetting review state. Each mediaIds entry must refer "
                        "to an owned upload that has been completed and sanitized."
                    ),
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "requestBody": _json_body(
                        "#/components/schemas/CreateObservationRequest"
                    ),
                    "responses": {
                        "201": _ok_response(
                            "Observation created (OBSERVATION_SUBMITTED).",
                            "#/components/schemas/ContributorObservationResponse",
                        ),
                        "200": _ok_response(
                            "Existing Observation returned on idempotent replay.",
                            "#/components/schemas/ContributorObservationResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "413": _error_response(
                            "An uploaded photo exceeds the 10 MB limit."
                        ),
                        "409": _error_response(
                            "Client UUID conflicts with another resource or media is not ready."
                        ),
                        "415": _error_response(
                            "An uploaded photo is not a supported image of its declared type."
                        ),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                },
            },
            "/v1/observations/{uuid}": {
                "get": {
                    "operationId": "getPublicObservation",
                    "summary": "Retrieve a single approved Observation for Public Visitors",
                    "tags": ["Public Exploration"],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "Approved Observation detail with strict Public Visitor privacy projections.",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PublicObservationDetailResponse",
                                    }
                                }
                            },
                        },
                        "404": _error_response("Observation not found or not approved."),
                        "503": _error_response("Database or Storage temporarily unavailable."),
                    },
                },
                "patch": {
                    "operationId": "updateMyObservationLegacyPath",
                    "summary": "Edit and resubmit an owned Observation in Needs Changes",
                    "description": (
                        "Compatibility alias for PATCH /v1/me/observations/{uuid}; "
                        "requires authentication and current Contributor Consent."
                    ),
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "requestBody": _json_body(
                        "#/components/schemas/UpdateObservationRequest"
                    ),
                    "responses": {
                        "200": _ok_response(
                            "Observation updated and resubmitted (OBSERVATION_UPDATED).",
                            "#/components/schemas/ContributorObservationResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "404": _error_response("Observation not found."),
                        "413": _error_response(
                            "An uploaded photo exceeds the 10 MB limit."
                        ),
                        "409": _error_response(
                            "Observation is not in Needs Changes or media is not ready."
                        ),
                        "415": _error_response(
                            "An uploaded photo is not a supported image of its declared type."
                        ),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/me/observations": {
                "get": {
                    "operationId": "listMyObservations",
                    "summary": "List the signed-in user's Observations",
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        *_pagination_parameters(DEFAULT_MY_OBSERVATIONS_LIMIT),
                        {
                            "name": "updated_since",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "string", "format": "date-time"},
                        },
                    ],
                    "responses": {
                        "200": _ok_response(
                            "Own Observations, including Exact Location and AI Analysis.",
                            "#/components/schemas/ContributorObservationListResponse",
                        ),
                        "400": _error_response(
                            "Invalid pagination or updated_since parameter."
                        ),
                        "401": _error_response("Authentication is required."),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/me/observations/{uuid}": {
                "get": {
                    "operationId": "getMyObservation",
                    "summary": "Retrieve one of the signed-in user's Observations",
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "responses": {
                        "200": _ok_response(
                            "Own Observation detail, including Exact Location and AI Analysis.",
                            "#/components/schemas/ContributorObservationResponse",
                        ),
                        "401": _error_response("Authentication is required."),
                        "404": _error_response("Observation not found."),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                },
                "patch": {
                    "operationId": "updateMyObservation",
                    "summary": "Edit and resubmit an owned Observation in Needs Changes",
                    "description": "Requires authentication and current Contributor Consent.",
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "requestBody": _json_body(
                        "#/components/schemas/UpdateObservationRequest"
                    ),
                    "responses": {
                        "200": _ok_response(
                            "Observation updated and resubmitted (OBSERVATION_UPDATED).",
                            "#/components/schemas/ContributorObservationResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "404": _error_response("Observation not found."),
                        "409": _error_response(
                            "Observation is not in Needs Changes or media is not ready."
                        ),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                },
            },
            "/v1/observations/{uuid}/withdraw": {
                "post": {
                    "operationId": "withdrawMyObservation",
                    "summary": "Withdraw an owned, unclaimed Observation",
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "responses": {
                        "200": _ok_response(
                            "Observation withdrawn (OBSERVATION_WITHDRAWN).",
                            "#/components/schemas/ObservationWithdrawalResponse",
                        ),
                        "401": _error_response("Authentication is required."),
                        "404": _error_response("Observation not found."),
                        "409": _error_response(
                            "Observation has been claimed or is no longer withdrawable."
                        ),
                        "503": _error_response(
                            "Database or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/review/queue": {
                "get": {
                    "operationId": "listReviewQueue",
                    "summary": "List Observations waiting for review",
                    "description": (
                        "Pending and claimed Observations, oldest submission first. "
                        "Never includes the caller's own Observations. Contributors are "
                        "shown by display name only."
                    ),
                    "tags": ["Reviewer"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "status",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "string", "enum": list(QUEUE_STATUSES)},
                        },
                        *_pagination_parameters(DEFAULT_REVIEW_QUEUE_LIMIT),
                    ],
                    "responses": {
                        "200": _ok_response(
                            "Review Queue (REVIEW_QUEUE_LISTED).",
                            "#/components/schemas/ReviewQueueResponse",
                        ),
                        "400": _error_response("Invalid status or pagination parameter."),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_REVIEWER_FORBIDDEN_DESCRIPTION),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/review/observations/{uuid}": {
                "get": {
                    "operationId": "getReviewObservation",
                    "summary": "Inspect an Observation for review",
                    "description": (
                        "Exact Location, notes, EXIF-stripped photos, AI Analysis, and "
                        "review history. Contributors are shown by display name only."
                    ),
                    "tags": ["Reviewer"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [dict(_REVIEW_UUID_PARAMETER)],
                    "responses": {
                        "200": _ok_response(
                            "Observation for review (OBSERVATION_OK).",
                            "#/components/schemas/ReviewObservationDetailResponse",
                        ),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_REVIEWER_FORBIDDEN_DESCRIPTION),
                        "404": _error_response("Observation not found."),
                        "503": _error_response(
                            "Database, Storage, or authentication service unavailable."
                        ),
                    },
                }
            },
            "/v1/review/observations/{uuid}/claim": {
                "post": _review_action(
                    "claimReviewObservation",
                    "Claim a pending Observation for review",
                    "Claiming an Observation you already hold is a no-op.",
                    "Observation claimed (OBSERVATION_CLAIMED).",
                    extra_errors={
                        "403": (
                            "Reviewers cannot claim their own Observation "
                            "(SELF_CLAIM_NOT_ALLOWED), " + _REVIEWER_FORBIDDEN_DESCRIPTION
                            + " " + _CONSENT_REQUIRED_DESCRIPTION
                        ),
                        "409": (
                            "Another Reviewer holds the Claim (ALREADY_CLAIMED), or the "
                            "Observation is not pending (INVALID_STATUS_TRANSITION)."
                        ),
                    },
                ),
            },
            "/v1/review/observations/{uuid}/unclaim": {
                "post": _review_action(
                    "unclaimReviewObservation",
                    "Release a Claim",
                    "The claimer may release their Claim; Administrators may release any Claim.",
                    "Claim released (OBSERVATION_UNCLAIMED).",
                    extra_errors={
                        "409": (
                            "You do not hold the Claim (CLAIM_REQUIRED), or the Observation "
                            "is not claimed (INVALID_STATUS_TRANSITION)."
                        ),
                    },
                ),
            },
            "/v1/review/observations/{uuid}/approve": {
                "post": _review_action(
                    "approveReviewObservation",
                    "Approve a claimed Observation",
                    "Requires the Claim and a Reviewer-confirmed Taxon: send taxonId "
                    "or approve an Observation that already has one.",
                    "Observation approved (OBSERVATION_APPROVED).",
                    request_schema="#/components/schemas/ReviewApproveRequest",
                    extra_errors={
                        "400": (
                            "No Taxon is linked (TAXON_REQUIRED), or a field is invalid "
                            "(VALIDATION_ERROR)."
                        ),
                        "409": (
                            "You do not hold the Claim (CLAIM_REQUIRED), or the Observation "
                            "is not claimed (INVALID_STATUS_TRANSITION)."
                        ),
                    },
                ),
            },
            "/v1/review/observations/{uuid}/request-changes": {
                "post": _review_action(
                    "requestChangesReviewObservation",
                    "Return a claimed Observation to the Contributor for changes",
                    "Requires the Claim and a reason, which the Contributor sees. "
                    "taxonId optionally links a Taxon.",
                    "Changes requested (OBSERVATION_CHANGES_REQUESTED).",
                    request_schema="#/components/schemas/ReviewRequestChangesRequest",
                    extra_errors={
                        "400": (
                            "The reason is missing or blank (REASON_REQUIRED), or a field "
                            "is invalid (VALIDATION_ERROR)."
                        ),
                        "409": (
                            "You do not hold the Claim (CLAIM_REQUIRED), or the Observation "
                            "is not claimed (INVALID_STATUS_TRANSITION)."
                        ),
                    },
                ),
            },
            "/v1/review/observations/{uuid}/reject": {
                "post": _review_action(
                    "rejectReviewObservation",
                    "Reject a claimed Observation",
                    "Requires the Claim and a reason.",
                    "Observation rejected (OBSERVATION_REJECTED).",
                    request_schema="#/components/schemas/ReviewRejectRequest",
                    extra_errors={
                        "400": (
                            "The reason is missing or blank (REASON_REQUIRED), or a field "
                            "is invalid (VALIDATION_ERROR)."
                        ),
                        "409": (
                            "You do not hold the Claim (CLAIM_REQUIRED), or the Observation "
                            "is not claimed (INVALID_STATUS_TRANSITION)."
                        ),
                    },
                ),
            },
            "/v1/review/observations/{uuid}/sensitivity": {
                "put": _review_action(
                    "setReviewObservationSensitivity",
                    "Flag or unflag an Observation as sensitive",
                    "Allowed on any Observation except rejected or withdrawn; no Claim "
                    "needed. If the Taxon is sensitive by default the Observation stays "
                    "sensitive; the response returns the resulting isSensitive.",
                    "Sensitivity updated (OBSERVATION_SENSITIVITY_UPDATED).",
                    request_schema="#/components/schemas/ReviewSensitivityRequest",
                    response_schema="#/components/schemas/ReviewSensitivityResultResponse",
                    extra_errors={
                        "409": "The Observation is rejected or withdrawn (INVALID_STATUS_TRANSITION).",
                    },
                ),
            },
            "/v1/privacy-notice": {
                "get": {
                    "operationId": "getPrivacyNotice",
                    "summary": "Get the Privacy Notice currently in effect",
                    "tags": ["Public"],
                    "security": [],
                    "responses": {
                        "200": _ok_response(
                            "Current Privacy Notice (PRIVACY_NOTICE_OK).",
                            "#/components/schemas/PrivacyNoticeResponse",
                        ),
                        "503": _error_response(
                            "No Privacy Notice is in effect, or the database is unavailable."
                        ),
                    },
                }
            },
            "/v1/privacy-notice/current": {
                "get": {
                    "operationId": "getCurrentPrivacyNotice",
                    "summary": "Get the current Privacy Notice (web compatibility alias)",
                    "description": "Compatibility alias for GET /v1/privacy-notice.",
                    "tags": ["Public"],
                    "security": [],
                    "responses": {
                        "200": _ok_response(
                            "Current Privacy Notice (PRIVACY_NOTICE_OK).",
                            "#/components/schemas/PrivacyNoticeResponse",
                        ),
                        "503": _error_response(
                            "No Privacy Notice is in effect, or the database is unavailable."
                        ),
                    },
                }
            },
            "/v1/me": {
                "get": {
                    "operationId": "getMyProfile",
                    "summary": "Get the signed-in user's profile and Consent state",
                    "description": "Does not require current Contributor Consent.",
                    "tags": ["Profile"],
                    "security": [{"BearerAuth": []}],
                    "responses": {
                        "200": _ok_response(
                            "Profile retrieved (PROFILE_OK).",
                            "#/components/schemas/UserProfileResponse",
                        ),
                        "401": _error_response("Authentication is required."),
                        "503": _error_response("Database or authentication service unavailable."),
                    },
                },
                "patch": {
                    "operationId": "updateMyProfile",
                    "summary": "Change the display name or attribution preference",
                    "description": (
                        "Does not require current Contributor Consent, so a user can "
                        "always correct their name or become anonymous. Writes an "
                        "Audit Log entry."
                    ),
                    "tags": ["Profile"],
                    "security": [{"BearerAuth": []}],
                    "requestBody": _json_body("#/components/schemas/ProfileUpdateRequest"),
                    "responses": {
                        "200": _ok_response(
                            "Profile updated (PROFILE_UPDATED).",
                            "#/components/schemas/UserProfileResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "503": _error_response("Database or authentication service unavailable."),
                    },
                },
            },
            "/v1/me/consent": {
                "post": {
                    "operationId": "recordMyConsent",
                    "summary": "Give or renew Contributor Consent",
                    "description": (
                        "Records Consent to the current Privacy Notice and the "
                        "CC BY-NC 4.0 license, with the display name and attribution "
                        "preference, in one update. The server sets the consent and "
                        "license acceptance times. Writes an Audit Log entry."
                    ),
                    "tags": ["Profile"],
                    "security": [{"BearerAuth": []}],
                    "requestBody": _json_body("#/components/schemas/ConsentRequest"),
                    "responses": {
                        "200": _ok_response(
                            "Contributor Consent recorded (CONSENT_RECORDED).",
                            "#/components/schemas/UserProfileResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "409": _error_response(
                            "privacyNoticeUuid is not the current Privacy Notice; "
                            "fetch GET /v1/privacy-notice again (CONFLICT)."
                        ),
                        "503": _error_response(
                            "No Privacy Notice is in effect, or a service is unavailable."
                        ),
                    },
                }
            },
            "/v1/uploads": {
                "post": {
                    "operationId": "createPhotoUpload",
                    "summary": "Get a signed URL to upload one photo",
                    "description": (
                        "Creates an unattached photo upload and returns a short-lived "
                        "signed URL. Upload the photo bytes with PUT to uploadUrl, "
                        "sending the same Content-Type as fileType, before expiresAt. "
                        "Then call POST /v1/uploads/{uuid}/complete before adding "
                        "mediaIds to an Observation. The signed URL is created without "
                        "upsert, so an existing object at that path cannot be overwritten. "
                        "This does not make the token inherently single-use or revocable. "
                        "Uploads never attached to an "
                        "Observation are deleted after 24 hours. Writes an Audit Log "
                        "entry."
                    ),
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "requestBody": _json_body("#/components/schemas/UploadRequest"),
                    "responses": {
                        "201": _ok_response(
                            "Signed upload URL issued (UPLOAD_URL_ISSUED).",
                            "#/components/schemas/UploadTicketResponse",
                        ),
                        "400": _error_response("One or more request fields are invalid."),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "413": _error_response(
                            "fileSize is larger than 10 MB (PAYLOAD_TOO_LARGE)."
                        ),
                        "415": _error_response(
                            "fileType is not image/jpeg, image/png, or image/webp "
                            "(UNSUPPORTED_MEDIA_TYPE)."
                        ),
                        "503": _error_response("Database, Storage, or authentication service unavailable."),
                    },
                }
            },
            "/v1/uploads/{uuid}/complete": {
                "post": {
                    "operationId": "completePhotoUpload",
                    "summary": "Process an uploaded photo so it can be attached",
                    "description": (
                        "Checks the uploaded photo's real type and size, removes all "
                        "metadata (EXIF, GPS, XMP, ICC, text), applies its orientation, "
                        "shrinks it to at most 4096 px on the long edge (never "
                        "enlarges), and stores the cleaned photo. Only the uploader can call it. "
                        "Safe to repeat: a processed photo is returned unchanged. When "
                        "the photo is refused (413 or 415) it is deleted; request a new "
                        "upload. Writes an Audit Log entry."
                    ),
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "description": "mediaId returned by POST /v1/uploads.",
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "responses": {
                        "200": _ok_response(
                            "Photo processed and ready to attach (UPLOAD_COMPLETED).",
                            "#/components/schemas/UploadedMediaResponse",
                        ),
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "404": _error_response("No upload with this id belongs to the caller."),
                        "409": _error_response(
                            "The photo has not been uploaded yet (MEDIA_NOT_READY)."
                        ),
                        "413": _error_response(
                            "The uploaded photo is larger than 10 MB (PAYLOAD_TOO_LARGE)."
                        ),
                        "415": _error_response(
                            "The uploaded file is not a readable, single-frame image of "
                            "the declared type (UNSUPPORTED_MEDIA_TYPE)."
                        ),
                        "503": _error_response("Database, Storage, or authentication service unavailable."),
                    },
                }
            },
            "/v1/me/observations/{uuid}/ai/retry": {
                "post": {
                    "operationId": "retryMyObservationAiAnalysis",
                    "summary": "Synchronously retry a failed AI Analysis on the Contributor's own Observation",
                    "tags": ["Contributor"],
                    "security": [{"BearerAuth": []}],
                    "parameters": [
                        {
                            "name": "uuid",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": (
                                "AI Analysis retry completed (AI_ANALYSIS_COMPLETED) or "
                                "unavailable (AI_ANALYSIS_UNAVAILABLE)."
                            ),
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/AiAnalysisResponse",
                                    }
                                }
                            },
                        },
                        "401": _error_response("Authentication is required."),
                        "403": _error_response(_CONSENT_REQUIRED_DESCRIPTION),
                        "404": _error_response("Observation not found."),
                        "409": _error_response(
                            "Observation is in a terminal status or AI Analysis is not failed."
                        ),
                        "429": {
                            "description": "AI Analysis retry rate limit exceeded.",
                            "headers": {
                                "Retry-After": {
                                    "description": "Seconds until the Contributor may retry.",
                                    "schema": {"type": "integer", "minimum": 1},
                                }
                            },
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/ErrorResponse",
                                    }
                                }
                            },
                        },
                        "503": _error_response("Database or authentication service unavailable."),
                    },
                }
            },
        },
        "components": {
            "securitySchemes": {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                }
            },
            "schemas": {
                "OperationCode": {
                    "type": "string",
                    "enum": [code.value for code in OperationCode],
                },
                "Feedback": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["opCode", "message"],
                    "properties": {
                        "opCode": {
                            "$ref": "#/components/schemas/OperationCode",
                        },
                        "message": {
                            "type": "string",
                        },
                    },
                },
                "Envelope": _envelope_schema({}),
                "HealthData": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["status"],
                    "properties": {
                        "status": {
                            "type": "string",
                            "const": "ok",
                        }
                    },
                },
                "HealthResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/HealthData"}
                ),
                "ReportCount": {
                    "oneOf": [
                        {"type": "integer", "minimum": 0},
                        {"type": "string", "const": "<5"},
                    ]
                },
                "ReportSummary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "dateFrom",
                        "dateTo",
                        "totalContributors",
                        "byStatus",
                        "byCategory",
                        "byMonth",
                    ],
                    "properties": {
                        "dateFrom": {"type": "string", "format": "date"},
                        "dateTo": {"type": "string", "format": "date"},
                        "totalContributors": {"type": "integer", "minimum": 0},
                        "byStatus": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "pending",
                                "claimed",
                                "needs_changes",
                                "approved",
                                "rejected",
                                "withdrawn",
                            ],
                            "properties": {
                                status: {"$ref": "#/components/schemas/ReportCount"}
                                for status in OBSERVATION_STATUS_DB_TO_API.values()
                            },
                        },
                        "byCategory": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": sorted(WILDLIFE_CATEGORIES),
                            "properties": {
                                category: {
                                    "$ref": "#/components/schemas/ReportCount"
                                }
                                for category in sorted(WILDLIFE_CATEGORIES)
                            },
                        },
                        "byMonth": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["month", "count"],
                                "properties": {
                                    "month": {
                                        "type": "string",
                                        "pattern": r"^\d{4}-(0[1-9]|1[0-2])$",
                                    },
                                    "count": {
                                        "$ref": "#/components/schemas/ReportCount"
                                    },
                                },
                            },
                        },
                    },
                },
                "ReportSummaryResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ReportSummary"}
                ),
                "WildlifeCategory": {
                    "type": "string",
                    "enum": sorted(WILDLIFE_CATEGORIES),
                },
                "ExactLocation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["latitude", "longitude"],
                    "properties": {
                        "latitude": {"type": "number", "minimum": -90, "maximum": 90},
                        "longitude": {"type": "number", "minimum": -180, "maximum": 180},
                    },
                },
                "CreateObservationRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "clientUuid",
                        "wildlifeCategory",
                        "isSensitive",
                        "exactLocation",
                        "mediaIds",
                    ],
                    "properties": {
                        "clientUuid": {"type": "string", "format": "uuid"},
                        "taxonId": {"type": ["string", "null"], "format": "uuid"},
                        "claimedName": {"type": ["string", "null"]},
                        "claimedScientificName": {"type": ["string", "null"]},
                        "wildlifeCategory": {
                            "$ref": "#/components/schemas/WildlifeCategory"
                        },
                        "observedOn": {"type": "string", "format": "date"},
                        "observedAt": {"type": "string", "format": "date-time"},
                        "exactLocation": {
                            "$ref": "#/components/schemas/ExactLocation"
                        },
                        "locationAccuracyM": {
                            "type": ["number", "null"],
                            "minimum": 0,
                        },
                        "isSensitive": {"type": "boolean"},
                        "fieldNotes": {"type": ["string", "null"]},
                        "description": {"type": ["string", "null"]},
                        "habitatNotes": {"type": ["string", "null"]},
                        "behaviorNotes": {"type": ["string", "null"]},
                        "mediaIds": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 5,
                            "items": {"type": "string", "format": "uuid"},
                        },
                    },
                    "oneOf": [
                        {"required": ["observedOn"]},
                        {"required": ["observedAt"]},
                    ],
                },
                "UpdateObservationRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "minProperties": 1,
                    "properties": {
                        "taxonId": {"type": ["string", "null"], "format": "uuid"},
                        "claimedName": {"type": ["string", "null"]},
                        "claimedScientificName": {"type": ["string", "null"]},
                        "wildlifeCategory": {
                            "$ref": "#/components/schemas/WildlifeCategory"
                        },
                        "observedOn": {"type": "string", "format": "date"},
                        "observedAt": {"type": "string", "format": "date-time"},
                        "exactLocation": {
                            "$ref": "#/components/schemas/ExactLocation"
                        },
                        "locationAccuracyM": {
                            "type": ["number", "null"],
                            "minimum": 0,
                        },
                        "isSensitive": {"type": "boolean"},
                        "fieldNotes": {"type": ["string", "null"]},
                        "description": {"type": ["string", "null"]},
                        "habitatNotes": {"type": ["string", "null"]},
                        "behaviorNotes": {"type": ["string", "null"]},
                        "mediaIds": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 5,
                            "items": {"type": "string", "format": "uuid"},
                        },
                    },
                    "not": {"required": ["observedOn", "observedAt"]},
                },
                "ContributorObservation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "id",
                        "status",
                        "taxon",
                        "claimedName",
                        "claimedScientificName",
                        "wildlifeCategory",
                        "observedOn",
                        "observedAt",
                        "exactLocation",
                        "locationAccuracyM",
                        "isSensitive",
                        "isClaimed",
                        "fieldNotes",
                        "description",
                        "habitatNotes",
                        "behaviorNotes",
                        "reviewReason",
                        "aiAnalysis",
                        "thumbnailUrl",
                        "photoUrls",
                        "mediaIds",
                        "submittedAt",
                        "statusChangedAt",
                    ],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "status": {
                            "type": "string",
                            "enum": [
                                "pending",
                                "claimed",
                                "needs_changes",
                                "approved",
                                "rejected",
                                "withdrawn",
                            ],
                        },
                        "taxon": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/TaxonSummary"},
                                {"type": "null"},
                            ]
                        },
                        "claimedName": {"type": ["string", "null"]},
                        "claimedScientificName": {"type": ["string", "null"]},
                        "wildlifeCategory": {
                            "$ref": "#/components/schemas/WildlifeCategory"
                        },
                        "observedOn": {"type": "string", "format": "date"},
                        "observedAt": {"type": "string", "format": "date-time"},
                        "exactLocation": {
                            "$ref": "#/components/schemas/ExactLocation"
                        },
                        "locationAccuracyM": {"type": ["number", "null"]},
                        "isSensitive": {"type": "boolean"},
                        "isClaimed": {"type": "boolean"},
                        "fieldNotes": {"type": "string"},
                        "description": {"type": ["string", "null"]},
                        "habitatNotes": {"type": ["string", "null"]},
                        "behaviorNotes": {"type": ["string", "null"]},
                        "reviewReason": {"type": ["string", "null"]},
                        "aiAnalysis": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/AiAnalysis"},
                                {"type": "null"},
                            ]
                        },
                        "thumbnailUrl": {"type": ["string", "null"], "format": "uri"},
                        "photoUrls": {
                            "type": "array",
                            "items": {"type": "string", "format": "uri"},
                        },
                        "mediaIds": {
                            "type": "array",
                            "items": {"type": "string", "format": "uuid"},
                        },
                        "submittedAt": {"type": ["string", "null"], "format": "date-time"},
                        "statusChangedAt": {
                            "type": ["string", "null"],
                            "format": "date-time",
                        },
                    },
                },
                "ContributorObservationResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ContributorObservation"}
                ),
                "ContributorObservationListResponse": _envelope_schema(
                    {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/ContributorObservation"},
                    }
                ),
                "ObservationWithdrawal": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "status"],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "status": {"type": "string", "const": "withdrawn"},
                    },
                },
                "ObservationWithdrawalResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ObservationWithdrawal"}
                ),
                "TaxonSummary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "id",
                        "commonName",
                        "scientificName",
                        "category",
                        "sensitiveByDefault",
                    ],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "commonName": {"type": "string"},
                        "scientificName": {"type": ["string", "null"]},
                        "category": {"$ref": "#/components/schemas/WildlifeCategory"},
                        "sensitiveByDefault": {"type": "boolean"},
                    },
                },
                "PublicLocation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "latitude",
                        "longitude",
                        "isGridMasked",
                        "gridPrecisionKm",
                    ],
                    "properties": {
                        "latitude": {"type": "number"},
                        "longitude": {"type": "number"},
                        "isGridMasked": {"type": "boolean"},
                        "gridPrecisionKm": {
                            "type": ["integer", "null"],
                            "enum": [GRID_PRECISION_KM, None],
                        },
                    },
                },
                "PublicObservation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_PUBLIC_OBSERVATION_PROPERTIES.keys()),
                    "properties": dict(_PUBLIC_OBSERVATION_PROPERTIES),
                },
                "PublicObservationDetail": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_PUBLIC_OBSERVATION_DETAIL_PROPERTIES.keys()),
                    "properties": dict(_PUBLIC_OBSERVATION_DETAIL_PROPERTIES),
                },
                "TaxaListResponse": _envelope_schema(
                    {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/TaxonSummary"},
                    }
                ),
                "PublicObservationListResponse": _envelope_schema(
                    {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/PublicObservation"},
                    }
                ),
                "PublicObservationDetailResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/PublicObservationDetail"}
                ),
                "AiSuggestion": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "commonName",
                        "scientificName",
                        "confidence",
                        "rationale",
                    ],
                    "properties": {
                        "commonName": {"type": "string"},
                        "scientificName": {"type": ["string", "null"]},
                        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                        "rationale": {"type": "string"},
                    },
                },
                "AiAnalysis": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "id",
                        "observationId",
                        "analysisType",
                        "status",
                        "provider",
                        "model",
                        "disclaimer",
                        "suggestions",
                        "updatedAt",
                    ],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "observationId": {"type": "string", "format": "uuid"},
                        "analysisType": {
                            "type": "string",
                            "enum": [AI_ANALYSIS_TYPE_SPECIES],
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "processing", "completed", "failed"],
                        },
                        "provider": {"type": "string"},
                        "model": {"type": "string"},
                        "disclaimer": {"type": "string", "const": AI_DISCLAIMER},
                        "suggestions": {
                            "type": "array",
                            "maxItems": 3,
                            "items": {"$ref": "#/components/schemas/AiSuggestion"},
                        },
                        "updatedAt": {"type": ["string", "null"], "format": "date-time"},
                    },
                },
                "AiAnalysisResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/AiAnalysis"}
                ),
                "PrivacyNotice": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["uuid", "version", "url", "effectiveAt"],
                    "properties": {
                        "uuid": {"type": "string", "format": "uuid"},
                        "version": {"type": "string"},
                        "url": {
                            "type": "string",
                            "description": (
                                "Absolute when PUBLIC_WEB_BASE_URL is set; otherwise "
                                "as stored, which may be a relative path."
                            ),
                        },
                        "effectiveAt": {"type": "string", "format": "date-time"},
                    },
                },
                "PrivacyNoticeResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/PrivacyNotice"}
                ),
                "AttributionPreference": {
                    "type": "string",
                    "enum": [preference.value for preference in AttributionPreference],
                },
                "UserProfile": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "displayName",
                        "role",
                        "attributionPreference",
                        "consentPolicyVersion",
                        "consentRecordedAt",
                        "consentCurrent",
                    ],
                    "properties": {
                        "displayName": {"type": "string"},
                        "role": {
                            "type": "string",
                            "enum": ["contributor", "reviewer", "administrator"],
                        },
                        "attributionPreference": {
                            "$ref": "#/components/schemas/AttributionPreference",
                        },
                        "consentPolicyVersion": {
                            "type": ["string", "null"],
                            "description": "Version of the Privacy Notice the user accepted.",
                        },
                        "consentRecordedAt": {
                            "type": ["string", "null"],
                            "format": "date-time",
                        },
                        "consentCurrent": {
                            "type": "boolean",
                            "description": (
                                "True when the accepted version is the one now in "
                                "effect. When false, write routes return 403 "
                                "CONSENT_REQUIRED until Consent is renewed."
                            ),
                        },
                    },
                },
                "UserProfileResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/UserProfile"}
                ),
                "ProfileUpdateRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "minProperties": 1,
                    "properties": {
                        "displayName": dict(_DISPLAY_NAME_SCHEMA),
                        "attributionPreference": {
                            "$ref": "#/components/schemas/AttributionPreference",
                        },
                    },
                },
                "ConsentRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "privacyNoticeUuid",
                        "acceptPrivacyNotice",
                        "acceptLicense",
                        "displayName",
                        "attributionPreference",
                    ],
                    "properties": {
                        "privacyNoticeUuid": {"type": "string", "format": "uuid"},
                        "acceptPrivacyNotice": {"type": "boolean", "const": True},
                        "acceptLicense": {
                            "type": "boolean",
                            "const": True,
                            "description": "Acceptance of the CC BY-NC 4.0 license.",
                        },
                        "displayName": dict(_DISPLAY_NAME_SCHEMA),
                        "attributionPreference": {
                            "$ref": "#/components/schemas/AttributionPreference",
                        },
                    },
                },
                "MediaFileType": {
                    "type": "string",
                    "enum": list(ALLOWED_FILE_TYPES),
                },
                "UploadRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["fileType", "fileSize"],
                    "properties": {
                        "fileType": {"$ref": "#/components/schemas/MediaFileType"},
                        "fileSize": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_FILE_SIZE,
                            "description": "Size in bytes of the photo to upload.",
                        },
                    },
                },
                "UploadTicket": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["mediaId", "uploadUrl", "storagePath", "expiresAt"],
                    "properties": {
                        "mediaId": {"type": "string", "format": "uuid"},
                        "uploadUrl": {
                            "type": "string",
                            "format": "uri",
                            "description": "Signed URL; PUT the photo bytes here.",
                        },
                        "storagePath": {
                            "type": "string",
                            "pattern": "^observations/[0-9a-f-]{36}$",
                        },
                        "expiresAt": {"type": "string", "format": "date-time"},
                    },
                },
                "UploadTicketResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/UploadTicket"}
                ),
                "UploadedMedia": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "mediaId",
                        "storagePath",
                        "fileType",
                        "fileSize",
                        "exifStrippedAt",
                    ],
                    "properties": {
                        "mediaId": {"type": "string", "format": "uuid"},
                        "storagePath": {"type": "string"},
                        "fileType": {"$ref": "#/components/schemas/MediaFileType"},
                        "fileSize": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_FILE_SIZE,
                            "description": "Size in bytes of the cleaned photo.",
                        },
                        "exifStrippedAt": {"type": "string", "format": "date-time"},
                    },
                },
                "UploadedMediaResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/UploadedMedia"}
                ),
                "ObservationStatus": {
                    "type": "string",
                    "enum": list(OBSERVATION_STATUS_DB_TO_API.values()),
                },
                "ReviewObservation": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_REVIEW_OBSERVATION_PROPERTIES),
                    "properties": dict(_REVIEW_OBSERVATION_PROPERTIES),
                },
                "ReviewEvent": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "action",
                        "reason",
                        "corrections",
                        "previousStatus",
                        "newStatus",
                        "byMe",
                        "createdAt",
                    ],
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "claim",
                                "unclaim",
                                "approve",
                                "reject",
                                "request_changes",
                                "flag_sensitive",
                                "unflag_sensitive",
                            ],
                        },
                        "reason": {"type": ["string", "null"]},
                        "corrections": {
                            "type": ["object", "null"],
                            "description": "Taxon or category changes as {field: {from, to}}.",
                        },
                        "previousStatus": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/ObservationStatus"},
                                {"type": "null"},
                            ]
                        },
                        "newStatus": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/ObservationStatus"},
                                {"type": "null"},
                            ]
                        },
                        "byMe": {"type": "boolean"},
                        "createdAt": {"type": "string", "format": "date-time"},
                    },
                },
                "ReviewObservationDetail": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_REVIEW_OBSERVATION_DETAIL_PROPERTIES),
                    "properties": dict(_REVIEW_OBSERVATION_DETAIL_PROPERTIES),
                },
                "ReviewQueueResponse": _envelope_schema(
                    {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/ReviewObservation"},
                    }
                ),
                "ReviewObservationDetailResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ReviewObservationDetail"}
                ),
                "ReviewApproveRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "taxonId": {"type": "string", "format": "uuid"},
                    },
                },
                "ReviewRequestChangesRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["reason"],
                    "properties": {
                        "reason": dict(_REASON_SCHEMA),
                        "taxonId": {"type": "string", "format": "uuid"},
                    },
                },
                "ReviewRejectRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["reason"],
                    "properties": {"reason": dict(_REASON_SCHEMA)},
                },
                "ReviewSensitivityRequest": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["isSensitive"],
                    "properties": {"isSensitive": {"type": "boolean"}},
                },
                "ReviewActionResult": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "status"],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "status": {"$ref": "#/components/schemas/ObservationStatus"},
                    },
                },
                "ReviewActionResultResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ReviewActionResult"}
                ),
                "ReviewSensitivityResult": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "status", "isSensitive"],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "status": {"$ref": "#/components/schemas/ObservationStatus"},
                        "isSensitive": {
                            "type": "boolean",
                            "description": "Resulting sensitivity; a sensitive-by-default Taxon keeps it true.",
                        },
                    },
                },
                "ReviewSensitivityResultResponse": _envelope_schema(
                    {"$ref": "#/components/schemas/ReviewSensitivityResult"}
                ),
                "ErrorResponse": _envelope_schema({"type": "null"}),
            },
        },
    }


__all__ = [
    "API_TITLE",
    "API_VERSION",
    "OPENAPI_VERSION",
    "build_openapi_spec",
]
