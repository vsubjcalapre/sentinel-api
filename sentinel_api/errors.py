from __future__ import annotations

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

from sentinel_api.auth import (
    ConsentRequiredError,
    InsufficientRoleError,
    InvalidBearerToken,
    MissingBearerToken,
    SessionAuthenticationNotConfigured,
)
from sentinel_api.database import (
    ConsentRejectedByDatabaseError,
    DatabaseError,
    OwnershipConflictError,
)
from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OperationCode
from sentinel_api.storage import StorageError


class ValidationError(Exception):
    """Raised when client query or request parameters fail validation."""


class ObservationNotFoundError(Exception):
    """Raised when an Observation is missing or is not owned by the caller."""


class ObservationConflictError(Exception):
    """Raised when a client UUID is already owned by another account."""


class ObservationInvalidStatusError(Exception):
    """Raised when a lifecycle action is not allowed in the current status."""


class ObservationMediaNotReadyError(Exception):
    """Raised when media is unowned, attached elsewhere, or not EXIF-clean."""


class ObservationAlreadyClaimedError(Exception):
    """Raised when another Reviewer already holds the Claim."""


class SelfClaimNotAllowedError(Exception):
    """Raised when a Reviewer tries to claim their own Observation."""


class ClaimRequiredError(Exception):
    """Raised when a Reviewer acts without holding the Observation's Claim."""


class ReasonRequiredError(Exception):
    """Raised when request changes or reject has no reason."""


class TaxonRequiredError(Exception):
    """Raised when approval has no Reviewer-confirmed Taxon."""


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(MissingBearerToken)
    @app.errorhandler(InvalidBearerToken)
    def handle_authentication_error(_error):
        return jsonify(make_envelope(None, OperationCode.AUTH_REQUIRED)), 401

    @app.errorhandler(SessionAuthenticationNotConfigured)
    def handle_unconfigured_auth(_error):
        return jsonify(make_envelope(None, OperationCode.AUTH_NOT_CONFIGURED)), 503

    @app.errorhandler(OwnershipConflictError)
    @app.errorhandler(InsufficientRoleError)
    def handle_forbidden(_error):
        return jsonify(make_envelope(None, OperationCode.FORBIDDEN)), 403

    # ConsentRejectedByDatabaseError subclasses DatabaseError; Flask picks the
    # most specific handler, so a consent trigger refusal is a non-retryable
    # 403 instead of a 503 that clients would retry forever.
    @app.errorhandler(ConsentRequiredError)
    @app.errorhandler(ConsentRejectedByDatabaseError)
    def handle_consent_required(_error):
        return jsonify(make_envelope(None, OperationCode.CONSENT_REQUIRED)), 403

    @app.errorhandler(ValidationError)
    def handle_validation_error(_error):
        return jsonify(make_envelope(None, OperationCode.VALIDATION_ERROR)), 400

    @app.errorhandler(ObservationNotFoundError)
    def handle_observation_not_found(_error):
        return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404

    @app.errorhandler(ObservationConflictError)
    def handle_observation_conflict(_error):
        return jsonify(make_envelope(None, OperationCode.CONFLICT)), 409

    @app.errorhandler(ObservationInvalidStatusError)
    def handle_observation_invalid_status(_error):
        return jsonify(make_envelope(None, OperationCode.INVALID_STATUS_TRANSITION)), 409

    @app.errorhandler(ObservationMediaNotReadyError)
    def handle_observation_media_not_ready(_error):
        return jsonify(make_envelope(None, OperationCode.MEDIA_NOT_READY)), 409

    @app.errorhandler(ObservationAlreadyClaimedError)
    def handle_already_claimed(_error):
        return jsonify(make_envelope(None, OperationCode.ALREADY_CLAIMED)), 409

    @app.errorhandler(SelfClaimNotAllowedError)
    def handle_self_claim(_error):
        return jsonify(make_envelope(None, OperationCode.SELF_CLAIM_NOT_ALLOWED)), 403

    @app.errorhandler(ClaimRequiredError)
    def handle_claim_required(_error):
        return jsonify(make_envelope(None, OperationCode.CLAIM_REQUIRED)), 409

    @app.errorhandler(ReasonRequiredError)
    def handle_reason_required(_error):
        return jsonify(make_envelope(None, OperationCode.REASON_REQUIRED)), 400

    @app.errorhandler(TaxonRequiredError)
    def handle_taxon_required(_error):
        return jsonify(make_envelope(None, OperationCode.TAXON_REQUIRED)), 400

    @app.errorhandler(DatabaseError)
    def handle_database_error(error):
        app.logger.error(
            "Supabase Database API request failed: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        return jsonify(make_envelope(None, OperationCode.DATABASE_UNAVAILABLE)), 503

    @app.errorhandler(StorageError)
    def handle_storage_error(error):
        app.logger.error(
            "Supabase Storage API request failed: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException):
        code = {
            400: OperationCode.BAD_REQUEST,
            401: OperationCode.AUTH_REQUIRED,
            403: OperationCode.FORBIDDEN,
            404: OperationCode.NOT_FOUND,
            405: OperationCode.METHOD_NOT_ALLOWED,
            413: OperationCode.PAYLOAD_TOO_LARGE,
            429: OperationCode.RATE_LIMITED,
            503: OperationCode.SERVICE_UNAVAILABLE,
        }.get(error.code, OperationCode.INTERNAL_ERROR)
        return jsonify(make_envelope(None, code)), error.code or 500

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        app.logger.error(
            "Unhandled request exception: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        return jsonify(make_envelope(None, OperationCode.INTERNAL_ERROR)), 500
