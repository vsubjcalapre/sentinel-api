from __future__ import annotations

from enum import Enum
from types import MappingProxyType


class OperationCode(str, Enum):
    AI_RETRY_QUEUED = "AI_RETRY_QUEUED"
    AI_ANALYSIS_FAILED = "AI_ANALYSIS_FAILED"
    AI_ANALYSIS_READY = "AI_ANALYSIS_READY"
    AUTH_NOT_CONFIGURED = "AUTH_NOT_CONFIGURED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    AUTH_UNAVAILABLE = "AUTH_UNAVAILABLE"
    BAD_REQUEST = "BAD_REQUEST"
    CONSENT_RECORDED = "CONSENT_RECORDED"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    CONFLICT = "CONFLICT"
    CORS_ORIGIN_DENIED = "CORS_ORIGIN_DENIED"
    CORS_PREFLIGHT_OK = "CORS_PREFLIGHT_OK"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    FORBIDDEN = "FORBIDDEN"
    FULL_SYNC_COMPLETED = "FULL_SYNC_COMPLETED"
    HEALTH_OK = "HEALTH_OK"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    MEDIA_ATTACHED = "MEDIA_ATTACHED"
    MEDIA_UPLOAD_READY = "MEDIA_UPLOAD_READY"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    NOT_FOUND = "NOT_FOUND"
    OBSERVATION_CREATED = "OBSERVATION_CREATED"
    OBSERVATION_LISTED = "OBSERVATION_LISTED"
    OBSERVATION_UPDATED = "OBSERVATION_UPDATED"
    OBSERVATION_WITHDRAWN = "OBSERVATION_WITHDRAWN"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    PUBLIC_DATA_READY = "PUBLIC_DATA_READY"
    PROFILE_UPDATED = "PROFILE_UPDATED"
    RATE_LIMITED = "RATE_LIMITED"
    REPORTS_READY = "REPORTS_READY"
    RETENTION_COMPLETED = "RETENTION_COMPLETED"
    REVIEW_CLAIMED = "REVIEW_CLAIMED"
    REVIEW_DECIDED = "REVIEW_DECIDED"
    REVIEW_QUEUE_READY = "REVIEW_QUEUE_READY"
    REVIEW_UNCLAIMED = "REVIEW_UNCLAIMED"
    SENSITIVITY_UPDATED = "SENSITIVITY_UPDATED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    SYNC_COUNT_READY = "SYNC_COUNT_READY"
    SYNC_PULL_READY = "SYNC_PULL_READY"
    SYNC_PUSH_READY = "SYNC_PUSH_READY"
    TAXA_READY = "TAXA_READY"
    WEB_PROXY_FORBIDDEN = "WEB_PROXY_FORBIDDEN"


OPERATION_MESSAGES = MappingProxyType(
    {
        OperationCode.AI_ANALYSIS_FAILED: "AI analysis could not be completed.",
        OperationCode.AI_ANALYSIS_READY: "AI-assisted suggestion is ready and unverified.",
        OperationCode.AI_RETRY_QUEUED: "AI analysis retry was queued.",
        OperationCode.AUTH_NOT_CONFIGURED: "Session authentication is not configured.",
        OperationCode.AUTH_REQUIRED: "Authentication is required.",
        OperationCode.AUTH_UNAVAILABLE: "Session authentication is temporarily unavailable.",
        OperationCode.BAD_REQUEST: "The request is invalid.",
        OperationCode.CONSENT_RECORDED: "Consent has been recorded.",
        OperationCode.CONSENT_REQUIRED: "Consent to the current Privacy Notice is required.",
        OperationCode.CONFLICT: "The requested operation conflicts with the current state.",
        OperationCode.CORS_ORIGIN_DENIED: "This origin is not allowed.",
        OperationCode.CORS_PREFLIGHT_OK: "Request is allowed.",
        OperationCode.DATABASE_UNAVAILABLE: "The database is temporarily unavailable.",
        OperationCode.FORBIDDEN: "This action is not allowed.",
        OperationCode.FULL_SYNC_COMPLETED: "Full synchronization page is ready.",
        OperationCode.HEALTH_OK: "Service is healthy.",
        OperationCode.INTERNAL_ERROR: "An unexpected error occurred.",
        OperationCode.MEDIA_ATTACHED: "Media was attached to the Observation.",
        OperationCode.MEDIA_UPLOAD_READY: "A private media upload is ready.",
        OperationCode.METHOD_NOT_ALLOWED: "This method is not allowed.",
        OperationCode.NOT_FOUND: "The requested resource was not found.",
        OperationCode.OBSERVATION_CREATED: "Observation was submitted.",
        OperationCode.OBSERVATION_LISTED: "Observations are ready.",
        OperationCode.OBSERVATION_UPDATED: "Observation was updated.",
        OperationCode.OBSERVATION_WITHDRAWN: "Observation was withdrawn.",
        OperationCode.PAYLOAD_TOO_LARGE: "The request payload is too large.",
        OperationCode.PUBLIC_DATA_READY: "Public information is ready.",
        OperationCode.PROFILE_UPDATED: "Profile was updated.",
        OperationCode.RATE_LIMITED: "Too many requests.",
        OperationCode.REPORTS_READY: "Report is ready.",
        OperationCode.RETENTION_COMPLETED: "Retention purge completed.",
        OperationCode.REVIEW_CLAIMED: "Observation was claimed for review.",
        OperationCode.REVIEW_DECIDED: "Review decision was recorded.",
        OperationCode.REVIEW_QUEUE_READY: "Review queue is ready.",
        OperationCode.REVIEW_UNCLAIMED: "Observation claim was released.",
        OperationCode.SENSITIVITY_UPDATED: "Observation sensitivity was updated.",
        OperationCode.SERVICE_UNAVAILABLE: "The service is temporarily unavailable.",
        OperationCode.SYNC_COUNT_READY: "Scoped row count is ready.",
        OperationCode.SYNC_PULL_READY: "Synchronization page is ready.",
        OperationCode.SYNC_PUSH_READY: "Synchronization batch was processed.",
        OperationCode.TAXA_READY: "Taxa are ready.",
        OperationCode.WEB_PROXY_FORBIDDEN: (
            "This route is available only through the web application."
        ),
    }
)
