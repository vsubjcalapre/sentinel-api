from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Blueprint, Flask, jsonify, request

from sentinel_api.ai_analysis import (
    AiRateLimiter,
    AiRetryConflictError,
    AiRetryInvalidStatusError,
    AiRetryNotFoundError,
    AiRetryRateLimitedError,
    AiStatus,
    DatabaseAiRateLimiter,
    GeminiSpeciesSuggestionProvider,
    SpeciesSuggestionProvider,
    retry_species_suggestion,
)
from sentinel_api.auth import current_user, require_auth, require_current_consent
from sentinel_api.config import Settings
from sentinel_api.database import SupabaseDatabase
from sentinel_api.envelope import make_envelope
from sentinel_api.errors import register_error_handlers
from sentinel_api.jwt_verifier import SessionVerifier
from sentinel_api.media import (
    MediaNotFoundError,
    MediaNotUploadedError,
    MediaTooLargeError,
    UnsupportedMediaTypeError,
    issue_upload,
    parse_upload_request,
    process_uploaded_media,
)
from sentinel_api.openapi import build_openapi_spec
from sentinel_api.operation_codes import OperationCode
from sentinel_api.profile import (
    ConsentNoticeOutdatedError,
    PrivacyNoticeUnavailableError,
    get_current_privacy_notice,
    parse_consent_request,
    parse_profile_update,
    record_consent,
    update_profile,
    user_profile_for,
)
from sentinel_api.public_exploration import (
    DEFAULT_OBSERVATIONS_LIMIT,
    DEFAULT_TAXA_LIMIT,
    get_public_observation_detail,
    list_public_observations,
    list_public_taxa,
    parse_observation_filters,
    parse_pagination,
)
from sentinel_api.retention_purge import (
    CronSecretNotConfiguredError,
    execute_retention_purge,
    verify_cron_authorization,
)
from sentinel_api.storage import SupabaseStorage


def create_app(
    settings: Settings | None = None,
    *,
    verifier: SessionVerifier | None = None,
    db: object | None = None,
    storage: object | None = None,
    ai_provider: SpeciesSuggestionProvider | None = None,
    ai_rate_limiter: AiRateLimiter | None = None,
) -> Flask:
    app = Flask(__name__)
    app_settings = settings or Settings.from_environment()
    app.config["SETTINGS"] = app_settings
    app.config["CORS_ALLOWED_ORIGINS"] = app_settings.cors_allowed_origins
    app.config["SESSION_VERIFIER"] = verifier
    app.config["DATABASE"] = db
    app.config["STORAGE"] = storage
    app.config["AI_PROVIDER"] = ai_provider
    app.config["AI_RATE_LIMITER"] = ai_rate_limiter

    def get_database():
        database = app.config.get("DATABASE")
        if database is None:
            database = SupabaseDatabase(settings=app_settings)
            app.config["DATABASE"] = database
        return database

    def get_storage():
        storage_client = app.config.get("STORAGE")
        if storage_client is None:
            storage_client = SupabaseStorage(settings=app_settings)
            app.config["STORAGE"] = storage_client
        return storage_client

    def get_ai_provider() -> SpeciesSuggestionProvider | None:
        provider = app.config.get("AI_PROVIDER")
        if provider is None:
            try:
                provider = GeminiSpeciesSuggestionProvider(settings=app_settings)
            except ValueError:
                return None
            app.config["AI_PROVIDER"] = provider
        return provider

    def get_ai_rate_limiter() -> AiRateLimiter:
        limiter = app.config.get("AI_RATE_LIMITER")
        if limiter is None:
            limiter = DatabaseAiRateLimiter()
            app.config["AI_RATE_LIMITER"] = limiter
        return limiter

    register_error_handlers(app)

    @app.before_request
    def handle_cors_preflight():
        if request.method != "OPTIONS" or request.url_rule is None:
            return None
        origin = request.headers.get("Origin")
        if origin not in app.config["CORS_ALLOWED_ORIGINS"]:
            return (
                make_envelope(None, OperationCode.CORS_ORIGIN_DENIED),
                403,
            )
        return make_envelope(None, OperationCode.CORS_PREFLIGHT_OK)

    @app.after_request
    def apply_cors(response):
        origin = request.headers.get("Origin")
        if origin is not None:
            response.vary.add("Origin")
        if origin in app.config["CORS_ALLOWED_ORIGINS"]:
            response.headers["Access-Control-Allow-Origin"] = origin
            methods = request.url_rule.methods if request.url_rule else {request.method}
            response.headers["Access-Control-Allow-Methods"] = ", ".join(
                sorted(method for method in methods if method != "HEAD")
            )
            response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Idempotency-Key"
            )
        return response

    v1 = Blueprint("v1", __name__, url_prefix="/v1")

    @v1.get("/health")
    def health():
        return make_envelope({"status": "ok"}, OperationCode.HEALTH_OK)

    @v1.get("/openapi.json")
    def v1_openapi():
        return jsonify(build_openapi_spec())

    @v1.get("/taxa")
    def v1_list_taxa():
        limit, offset = parse_pagination(request.args, default_limit=DEFAULT_TAXA_LIMIT)
        taxa = list_public_taxa(get_database(), limit=limit, offset=offset)
        return make_envelope(taxa, OperationCode.TAXA_LISTED)

    @v1.get("/observations")
    def v1_list_observations():
        category, date_from, date_to = parse_observation_filters(request.args)
        limit, offset = parse_pagination(
            request.args,
            default_limit=DEFAULT_OBSERVATIONS_LIMIT,
        )
        observations = list_public_observations(
            get_database(),
            get_storage(),
            category=category,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return make_envelope(observations, OperationCode.OBSERVATIONS_LISTED)

    @v1.get("/observations/<uuid>")
    def v1_get_observation(uuid: str):
        detail = get_public_observation_detail(
            get_database(),
            get_storage(),
            uuid,
        )
        if detail is None:
            return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404
        return make_envelope(detail, OperationCode.OBSERVATION_OK)

    @v1.get("/privacy-notice")
    def v1_get_privacy_notice():
        try:
            notice = get_current_privacy_notice(
                get_database(),
                public_web_base_url=app_settings.public_web_base_url,
            )
        except PrivacyNoticeUnavailableError:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        return make_envelope(notice, OperationCode.PRIVACY_NOTICE_OK)

    # Profile and Consent routes need a session but never current Consent:
    # a Contributor must be able to read their profile, give or renew Consent,
    # and correct their display name or attribution at any time.
    # GET and PATCH share one rule so CORS preflight advertises both methods.
    @v1.route("/me", methods=["GET", "PATCH"])
    @require_auth
    def v1_me():
        if request.method == "PATCH":
            values = parse_profile_update(request.get_json(silent=True))
            profile = update_profile(get_database(), current_user(), values)
            return make_envelope(profile, OperationCode.PROFILE_UPDATED)
        return make_envelope(
            user_profile_for(get_database(), current_user()),
            OperationCode.PROFILE_OK,
        )

    @v1.post("/me/consent")
    @require_auth
    def v1_record_my_consent():
        consent = parse_consent_request(request.get_json(silent=True))
        try:
            profile = record_consent(get_database(), current_user(), consent)
        except PrivacyNoticeUnavailableError:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        except ConsentNoticeOutdatedError:
            return jsonify(make_envelope(None, OperationCode.CONFLICT)), 409
        return make_envelope(profile, OperationCode.CONSENT_RECORDED)

    # Photo uploads (ADR-0002): issue a signed upload URL, then strip the
    # uploaded photo's metadata once the client reports the upload complete.
    @v1.post("/uploads")
    @require_auth
    @require_current_consent
    def v1_create_upload():
        try:
            upload_request = parse_upload_request(request.get_json(silent=True))
        except UnsupportedMediaTypeError:
            return jsonify(make_envelope(None, OperationCode.UNSUPPORTED_MEDIA_TYPE)), 415
        except MediaTooLargeError:
            return jsonify(make_envelope(None, OperationCode.PAYLOAD_TOO_LARGE)), 413
        upload = issue_upload(
            get_database(),
            get_storage(),
            current_user(),
            upload_request,
        )
        return jsonify(make_envelope(upload, OperationCode.UPLOAD_URL_ISSUED)), 201

    @v1.post("/uploads/<uuid>/complete")
    @require_auth
    @require_current_consent
    def v1_complete_upload(uuid: str):
        try:
            media = process_uploaded_media(
                get_database(),
                get_storage(),
                uuid,
                current_user().account_uuid,
            )
        except MediaNotFoundError:
            return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404
        except MediaNotUploadedError:
            return jsonify(make_envelope(None, OperationCode.MEDIA_NOT_READY)), 409
        except UnsupportedMediaTypeError:
            return jsonify(make_envelope(None, OperationCode.UNSUPPORTED_MEDIA_TYPE)), 415
        except MediaTooLargeError:
            return jsonify(make_envelope(None, OperationCode.PAYLOAD_TOO_LARGE)), 413
        return make_envelope(media, OperationCode.UPLOAD_COMPLETED)

    @v1.post("/me/observations/<uuid>/ai/retry")
    @require_auth
    @require_current_consent
    def v1_retry_my_observation_ai(uuid: str):
        user = current_user()
        storage_client = app.config.get("STORAGE")
        if storage_client is None:
            try:
                storage_client = get_storage()
            except ValueError:
                storage_client = None
        try:
            analysis = retry_species_suggestion(
                get_database(),
                storage_client,
                observation_uuid=uuid,
                account_uuid=user.account_uuid,
                provider=get_ai_provider(),
                rate_limiter=get_ai_rate_limiter(),
            )
        except AiRetryNotFoundError:
            return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404
        except AiRetryInvalidStatusError:
            return (
                jsonify(make_envelope(None, OperationCode.INVALID_STATUS_TRANSITION)),
                409,
            )
        except AiRetryConflictError:
            return jsonify(make_envelope(None, OperationCode.CONFLICT)), 409
        except AiRetryRateLimitedError as error:
            response = jsonify(make_envelope(None, OperationCode.RATE_LIMITED))
            response.headers["Retry-After"] = str(error.retry_after_seconds)
            return response, 429

        op_code = (
            OperationCode.AI_ANALYSIS_COMPLETED
            if analysis["status"] == AiStatus.COMPLETED.value
            else OperationCode.AI_ANALYSIS_UNAVAILABLE
        )
        return make_envelope(analysis, op_code)

    @v1.route("/internal/retention-purge", methods=["GET", "POST"])
    def v1_internal_retention_purge():
        try:
            verify_cron_authorization(
                request.headers.get("Authorization"),
                app_settings,
            )
        except CronSecretNotConfiguredError:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503

        summary = execute_retention_purge(get_database(), get_storage())
        if summary.storage_objects_failed > 0:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        return make_envelope(
            summary.to_dict(),
            OperationCode.RETENTION_PURGE_COMPLETED,
        )

    app.register_blueprint(v1)
    app.add_url_rule("/api/health", endpoint="legacy_health", view_func=health, methods=["GET"])

    return app


app = create_app()


if __name__ == "__main__":
    load_dotenv()
    local_app = create_app()
    local_app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
