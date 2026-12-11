from __future__ import annotations

from sentinel_api.ai_analysis import AI_ANALYSIS_TYPE_SPECIES, AI_DISCLAIMER
from sentinel_api.database import MAX_PAGE_SIZE
from sentinel_api.media import ALLOWED_FILE_TYPES, MAX_FILE_SIZE
from sentinel_api.operation_codes import OperationCode
from sentinel_api.profile import DISPLAY_NAME_MAX_LENGTH, AttributionPreference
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
API_VERSION = "1.3.0"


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
