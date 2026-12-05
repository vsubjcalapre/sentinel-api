from __future__ import annotations

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

from sentinel_api.auth import (
    InvalidBearerToken,
    MissingBearerToken,
    SessionAuthenticationNotConfigured,
    SessionVerificationUnavailable,
)
from sentinel_api.database import DatabaseError
from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OperationCode


class AccessDenied(Exception):
    """Raised when an authenticated session lacks the required role or scope."""


class ConsentRequired(Exception):
    """Raised when a Contributor has not accepted the current Privacy Notice."""


class ResourceNotFound(Exception):
    """Raised when a requested row is not visible to the current session."""


class RequestConflict(Exception):
    """Raised when an operation conflicts with the current resource state."""


class ServiceUnavailable(Exception):
    """Raised when a required external service or secret is unavailable."""


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(MissingBearerToken)
    @app.errorhandler(InvalidBearerToken)
    def handle_authentication_error(_error):
        return jsonify(make_envelope(None, OperationCode.AUTH_REQUIRED)), 401

    @app.errorhandler(SessionAuthenticationNotConfigured)
    def handle_unconfigured_auth(_error):
        return jsonify(make_envelope(None, OperationCode.AUTH_NOT_CONFIGURED)), 503

    @app.errorhandler(SessionVerificationUnavailable)
    def handle_auth_unavailable(_error):
        return jsonify(make_envelope(None, OperationCode.AUTH_UNAVAILABLE)), 503

    @app.errorhandler(AccessDenied)
    def handle_forbidden(_error):
        return jsonify(make_envelope(None, OperationCode.FORBIDDEN)), 403

    @app.errorhandler(ConsentRequired)
    def handle_consent_required(_error):
        return jsonify(make_envelope(None, OperationCode.CONSENT_REQUIRED)), 403

    @app.errorhandler(ResourceNotFound)
    def handle_resource_not_found(_error):
        return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404

    @app.errorhandler(RequestConflict)
    def handle_conflict(_error):
        return jsonify(make_envelope(None, OperationCode.CONFLICT)), 409

    @app.errorhandler(ServiceUnavailable)
    def handle_service_unavailable(_error):
        return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503

    @app.errorhandler(DatabaseError)
    def handle_database_error(error):
        if error.code == "42501":
            return jsonify(make_envelope(None, OperationCode.FORBIDDEN)), 403
        app.logger.error(
            "Supabase Database API request failed: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        return jsonify(make_envelope(None, OperationCode.DATABASE_UNAVAILABLE)), 503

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
