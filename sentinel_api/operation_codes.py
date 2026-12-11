from __future__ import annotations

from enum import Enum
from types import MappingProxyType


class OperationCode(str, Enum):
    AI_ANALYSIS_COMPLETED = "AI_ANALYSIS_COMPLETED"
    AI_ANALYSIS_UNAVAILABLE = "AI_ANALYSIS_UNAVAILABLE"
    ALREADY_CLAIMED = "ALREADY_CLAIMED"
    AUTH_NOT_CONFIGURED = "AUTH_NOT_CONFIGURED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    BAD_REQUEST = "BAD_REQUEST"
    CLAIM_REQUIRED = "CLAIM_REQUIRED"
    CONFLICT = "CONFLICT"
    CONSENT_RECORDED = "CONSENT_RECORDED"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    CORS_ORIGIN_DENIED = "CORS_ORIGIN_DENIED"
    CORS_PREFLIGHT_OK = "CORS_PREFLIGHT_OK"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    FORBIDDEN = "FORBIDDEN"
    HEALTH_OK = "HEALTH_OK"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INVALID_STATUS_TRANSITION = "INVALID_STATUS_TRANSITION"
    MEDIA_NOT_READY = "MEDIA_NOT_READY"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    NOT_FOUND = "NOT_FOUND"
    OBSERVATION_APPROVED = "OBSERVATION_APPROVED"
    OBSERVATION_CHANGES_REQUESTED = "OBSERVATION_CHANGES_REQUESTED"
    OBSERVATION_CLAIMED = "OBSERVATION_CLAIMED"
    OBSERVATION_OK = "OBSERVATION_OK"
    OBSERVATION_REJECTED = "OBSERVATION_REJECTED"
    OBSERVATION_SENSITIVITY_UPDATED = "OBSERVATION_SENSITIVITY_UPDATED"
    OBSERVATION_SUBMITTED = "OBSERVATION_SUBMITTED"
    OBSERVATION_UNCLAIMED = "OBSERVATION_UNCLAIMED"
    OBSERVATION_UPDATED = "OBSERVATION_UPDATED"
    OBSERVATION_WITHDRAWN = "OBSERVATION_WITHDRAWN"
    OBSERVATIONS_LISTED = "OBSERVATIONS_LISTED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    PRIVACY_NOTICE_OK = "PRIVACY_NOTICE_OK"
    PROFILE_OK = "PROFILE_OK"
    PROFILE_UPDATED = "PROFILE_UPDATED"
    RATE_LIMITED = "RATE_LIMITED"
    REASON_REQUIRED = "REASON_REQUIRED"
    REPORT_GENERATED = "REPORT_GENERATED"
    RETENTION_PURGE_COMPLETED = "RETENTION_PURGE_COMPLETED"
    REVIEW_QUEUE_LISTED = "REVIEW_QUEUE_LISTED"
    SELF_CLAIM_NOT_ALLOWED = "SELF_CLAIM_NOT_ALLOWED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    TAXA_LISTED = "TAXA_LISTED"
    TAXON_REQUIRED = "TAXON_REQUIRED"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    UPLOAD_COMPLETED = "UPLOAD_COMPLETED"
    UPLOAD_URL_ISSUED = "UPLOAD_URL_ISSUED"
    VALIDATION_ERROR = "VALIDATION_ERROR"


OPERATION_MESSAGES = MappingProxyType(
    {
        OperationCode.AI_ANALYSIS_COMPLETED: "AI Analysis completed.",
        OperationCode.AI_ANALYSIS_UNAVAILABLE: "AI Analysis is currently unavailable.",
        OperationCode.ALREADY_CLAIMED: "This Observation is already claimed by another Reviewer.",
        OperationCode.AUTH_NOT_CONFIGURED: "Session authentication is not configured.",
        OperationCode.AUTH_REQUIRED: "Authentication is required.",
        OperationCode.BAD_REQUEST: "The request is invalid.",
        OperationCode.CLAIM_REQUIRED: "You must hold an active Claim on this Observation.",
        OperationCode.CONFLICT: "The request conflicts with the current resource state.",
        OperationCode.CONSENT_RECORDED: "Contributor Consent recorded.",
        OperationCode.CONSENT_REQUIRED: "Current Contributor Consent is required.",
        OperationCode.CORS_ORIGIN_DENIED: "This origin is not allowed.",
        OperationCode.CORS_PREFLIGHT_OK: "Request is allowed.",
        OperationCode.DATABASE_UNAVAILABLE: "The database is temporarily unavailable.",
        OperationCode.FORBIDDEN: "This action is not allowed.",
        OperationCode.HEALTH_OK: "Service is healthy.",
        OperationCode.INTERNAL_ERROR: "An unexpected error occurred.",
        OperationCode.INVALID_STATUS_TRANSITION: (
            "This action is not allowed for the Observation's current status."
        ),
        OperationCode.MEDIA_NOT_READY: "One or more attached photos are not ready.",
        OperationCode.METHOD_NOT_ALLOWED: "This method is not allowed.",
        OperationCode.NOT_FOUND: "The requested resource was not found.",
        OperationCode.OBSERVATION_APPROVED: "Observation approved.",
        OperationCode.OBSERVATION_CHANGES_REQUESTED: "Changes requested on Observation.",
        OperationCode.OBSERVATION_CLAIMED: "Observation claimed for review.",
        OperationCode.OBSERVATION_OK: "Observation retrieved.",
        OperationCode.OBSERVATION_REJECTED: "Observation rejected.",
        OperationCode.OBSERVATION_SENSITIVITY_UPDATED: "Observation sensitivity updated.",
        OperationCode.OBSERVATION_SUBMITTED: "Observation submitted.",
        OperationCode.OBSERVATION_UNCLAIMED: "Observation claim released.",
        OperationCode.OBSERVATION_UPDATED: "Observation updated and resubmitted for review.",
        OperationCode.OBSERVATION_WITHDRAWN: "Observation withdrawn.",
        OperationCode.OBSERVATIONS_LISTED: "Observations retrieved.",
        OperationCode.PAYLOAD_TOO_LARGE: "The request payload is too large.",
        OperationCode.PRIVACY_NOTICE_OK: "Current Privacy Notice retrieved.",
        OperationCode.PROFILE_OK: "Profile retrieved.",
        OperationCode.PROFILE_UPDATED: "Profile updated.",
        OperationCode.RATE_LIMITED: "Too many requests.",
        OperationCode.REASON_REQUIRED: "A reason is required for this review decision.",
        OperationCode.REPORT_GENERATED: "Report generated.",
        OperationCode.RETENTION_PURGE_COMPLETED: "Retention Purge completed.",
        OperationCode.REVIEW_QUEUE_LISTED: "Review Queue retrieved.",
        OperationCode.SELF_CLAIM_NOT_ALLOWED: "Reviewers cannot claim their own Observation.",
        OperationCode.SERVICE_UNAVAILABLE: "The service is temporarily unavailable.",
        OperationCode.TAXA_LISTED: "Taxa retrieved.",
        OperationCode.TAXON_REQUIRED: "A confirmed Taxon is required to approve an Observation.",
        OperationCode.UNSUPPORTED_MEDIA_TYPE: "This media file type is not supported.",
        OperationCode.UPLOAD_COMPLETED: "Photo processed and ready to attach.",
        OperationCode.UPLOAD_URL_ISSUED: "Signed photo upload URL issued.",
        OperationCode.VALIDATION_ERROR: "One or more request fields are invalid.",
    }
)
