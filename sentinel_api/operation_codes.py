from __future__ import annotations

from enum import Enum
from types import MappingProxyType


class OperationCode(str, Enum):
    AUTH_NOT_CONFIGURED = "AUTH_NOT_CONFIGURED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    BAD_REQUEST = "BAD_REQUEST"
    CORS_ORIGIN_DENIED = "CORS_ORIGIN_DENIED"
    CORS_PREFLIGHT_OK = "CORS_PREFLIGHT_OK"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    FORBIDDEN = "FORBIDDEN"
    HEALTH_OK = "HEALTH_OK"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    NOT_FOUND = "NOT_FOUND"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    RATE_LIMITED = "RATE_LIMITED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    WEB_PROXY_FORBIDDEN = "WEB_PROXY_FORBIDDEN"


OPERATION_MESSAGES = MappingProxyType(
    {
        OperationCode.AUTH_NOT_CONFIGURED: "Session authentication is not configured.",
        OperationCode.AUTH_REQUIRED: "Authentication is required.",
        OperationCode.BAD_REQUEST: "The request is invalid.",
        OperationCode.CORS_ORIGIN_DENIED: "This origin is not allowed.",
        OperationCode.CORS_PREFLIGHT_OK: "Request is allowed.",
        OperationCode.DATABASE_UNAVAILABLE: "The database is temporarily unavailable.",
        OperationCode.FORBIDDEN: "This action is not allowed.",
        OperationCode.HEALTH_OK: "Service is healthy.",
        OperationCode.INTERNAL_ERROR: "An unexpected error occurred.",
        OperationCode.METHOD_NOT_ALLOWED: "This method is not allowed.",
        OperationCode.NOT_FOUND: "The requested resource was not found.",
        OperationCode.PAYLOAD_TOO_LARGE: "The request payload is too large.",
        OperationCode.RATE_LIMITED: "Too many requests.",
        OperationCode.SERVICE_UNAVAILABLE: "The service is temporarily unavailable.",
        OperationCode.WEB_PROXY_FORBIDDEN: (
            "This route is available only through the web application."
        ),
    }
)
