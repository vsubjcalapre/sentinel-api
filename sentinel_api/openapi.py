from __future__ import annotations

from sentinel_api.operation_codes import OperationCode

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
