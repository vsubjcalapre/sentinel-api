from __future__ import annotations

from sentinel_api.ai_analysis import AI_ANALYSIS_TYPE_SPECIES, AI_DISCLAIMER
from sentinel_api.database import MAX_PAGE_SIZE
from sentinel_api.operation_codes import OperationCode
from sentinel_api.public_exploration import (
    DEFAULT_OBSERVATIONS_LIMIT,
    DEFAULT_TAXA_LIMIT,
    GRID_PRECISION_KM,
    PUBLIC_LICENSE,
)
from sentinel_api.translation import WILDLIFE_CATEGORIES

OPENAPI_VERSION = "3.1.0"
API_TITLE = "BioMap Leyte API"
API_VERSION = "1.1.0"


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
                }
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
                        "403": _error_response("Current Contributor Consent is required."),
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
