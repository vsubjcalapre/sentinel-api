from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Blueprint, Flask, Response, jsonify, request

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
from sentinel_api.auth import (
    UserRole,
    current_user,
    require_auth,
    require_current_consent,
    require_role,
)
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
from sentinel_api.observations import (
    get_my_observation,
    list_my_observations,
    parse_create_observation_request,
    parse_update_observation_request,
    submit_observation,
    update_my_observation,
    withdraw_my_observation,
)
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
from sentinel_api.report_audit import record_report_access
from sentinel_api.report_csv import render_report_csv
from sentinel_api.reports import get_report, parse_report_query
from sentinel_api.public_exploration import (
    DEFAULT_OBSERVATIONS_LIMIT,
    DEFAULT_TAXA_LIMIT,
    get_public_observation_detail,
    list_public_observations,
    list_public_taxa,
    parse_observation_filters,
    parse_pagination,
)
from sentinel_api.review import (
    apply_review,
    get_review_observation,
    list_review_queue,
    parse_approve_request,
    parse_empty_request,
    parse_reject_request,
    parse_request_changes_request,
    parse_sensitivity_request,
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

    def get_configured_storage():
        try:
            return get_storage()
        except ValueError:
            return None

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

    @app.errorhandler(MediaTooLargeError)
    def handle_media_too_large(_error):
        return jsonify(make_envelope(None, OperationCode.PAYLOAD_TOO_LARGE)), 413

    @app.errorhandler(UnsupportedMediaTypeError)
    def handle_unsupported_media_type(_error):
        return jsonify(make_envelope(None, OperationCode.UNSUPPORTED_MEDIA_TYPE)), 415

    @app.errorhandler(MediaNotFoundError)
    def handle_media_not_found(_error):
        return jsonify(make_envelope(None, OperationCode.NOT_FOUND)), 404

    @app.errorhandler(MediaNotUploadedError)
    def handle_media_not_uploaded(_error):
        return jsonify(make_envelope(None, OperationCode.MEDIA_NOT_READY)), 409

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

    @v1.get("/reports")
    @require_auth
    @require_role(UserRole.ADMINISTRATOR)
    def v1_reports():
        date_from, date_to, report_format = parse_report_query(request.args)
        actor = current_user()
        summary = get_report(get_database(), date_from, date_to)
        if report_format == "csv":
            csv_content = render_report_csv(summary)
            record_report_access(actor, date_from, date_to, report_format)
            return Response(
                csv_content,
                mimetype="text/csv",
                headers={"Content-Disposition": "attachment"},
            )

        record_report_access(actor, date_from, date_to, report_format)
        return make_envelope(summary, OperationCode.REPORT_GENERATED)

    @v1.post("/uploads")
    @require_auth
    @require_current_consent
    def v1_create_upload():
        upload_request = parse_upload_request(request.get_json(silent=True))
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        upload = issue_upload(
            get_database(),
            storage_client,
            current_user(),
            upload_request,
        )
        return make_envelope(upload, OperationCode.UPLOAD_URL_ISSUED), 201

    @v1.post("/observations")
    @require_auth
    @require_current_consent
    def v1_submit_observation():
        client_uuid, values, media_uuids = parse_create_observation_request(
            request.get_json(silent=True)
        )
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        user = current_user()
        observation, created = submit_observation(
            get_database(),
            storage_client,
            account_uuid=user.account_uuid,
            client_uuid=client_uuid,
            payload=values,
            media_uuids=media_uuids,
            ai_provider=get_ai_provider(),
            ai_rate_limiter=get_ai_rate_limiter(),
        )
        response = make_envelope(observation, OperationCode.OBSERVATION_SUBMITTED)
        return response, 201 if created else 200

    @v1.get("/me/observations")
    @require_auth
    def v1_list_my_observations():
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        observations = list_my_observations(
            get_database(),
            storage_client,
            account_uuid=current_user().account_uuid,
            args=request.args,
        )
        return make_envelope(observations, OperationCode.OBSERVATIONS_LISTED)

    @v1.get("/me/observations/<uuid>")
    @require_auth
    def v1_get_my_observation(uuid: str):
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        observation = get_my_observation(
            get_database(),
            storage_client,
            account_uuid=current_user().account_uuid,
            observation_uuid=uuid,
        )
        return make_envelope(observation, OperationCode.OBSERVATION_OK)

    @v1.patch("/observations/<uuid>")
    @v1.patch("/me/observations/<uuid>")
    @require_auth
    @require_current_consent
    def v1_update_my_observation(uuid: str):
        values, media_uuids = parse_update_observation_request(
            request.get_json(silent=True)
        )
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        user = current_user()
        observation = update_my_observation(
            get_database(),
            storage_client,
            account_uuid=user.account_uuid,
            observation_uuid=uuid,
            payload=values,
            media_uuids=media_uuids,
            ai_provider=get_ai_provider(),
            ai_rate_limiter=get_ai_rate_limiter(),
        )
        return make_envelope(observation, OperationCode.OBSERVATION_UPDATED)

    @v1.post("/observations/<uuid>/withdraw")
    @require_auth
    @require_current_consent
    def v1_withdraw_my_observation(uuid: str):
        result = withdraw_my_observation(
            get_database(),
            account_uuid=current_user().account_uuid,
            observation_uuid=uuid,
        )
        return make_envelope(result, OperationCode.OBSERVATION_WITHDRAWN)

    # Reviewer workflow (issue #11). Reviewers and Administrators only; every
    # write also needs current Consent. The database function rechecks role,
    # Consent, Claim, and status, and writes the review_event and Audit Log.
    reviewer_roles = (UserRole.REVIEWER, UserRole.ADMINISTRATOR)

    def run_review_action(operation: str, uuid: str, payload, op_code: OperationCode):
        result = apply_review(
            get_database(),
            operation=operation,
            reviewer_uuid=current_user().account_uuid,
            observation_uuid=uuid,
            payload=payload,
        )
        return make_envelope(result, op_code)

    @v1.get("/review/queue")
    @require_auth
    @require_role(*reviewer_roles)
    def v1_review_queue():
        queue = list_review_queue(
            get_database(),
            get_storage(),
            reviewer_uuid=current_user().account_uuid,
            args=request.args,
        )
        return make_envelope(queue, OperationCode.REVIEW_QUEUE_LISTED)

    @v1.get("/review/observations/<uuid>")
    @require_auth
    @require_role(*reviewer_roles)
    def v1_review_observation(uuid: str):
        observation = get_review_observation(
            get_database(),
            get_storage(),
            reviewer_uuid=current_user().account_uuid,
            observation_uuid=uuid,
        )
        return make_envelope(observation, OperationCode.OBSERVATION_OK)

    @v1.post("/review/observations/<uuid>/claim")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_claim(uuid: str):
        payload = parse_empty_request(request.get_json(silent=True))
        return run_review_action("claim", uuid, payload, OperationCode.OBSERVATION_CLAIMED)

    @v1.post("/review/observations/<uuid>/unclaim")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_unclaim(uuid: str):
        payload = parse_empty_request(request.get_json(silent=True))
        return run_review_action("unclaim", uuid, payload, OperationCode.OBSERVATION_UNCLAIMED)

    @v1.post("/review/observations/<uuid>/approve")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_approve(uuid: str):
        payload = parse_approve_request(request.get_json(silent=True))
        return run_review_action("approve", uuid, payload, OperationCode.OBSERVATION_APPROVED)

    @v1.post("/review/observations/<uuid>/request-changes")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_request_changes(uuid: str):
        payload = parse_request_changes_request(request.get_json(silent=True))
        return run_review_action(
            "request_changes", uuid, payload, OperationCode.OBSERVATION_CHANGES_REQUESTED
        )

    @v1.post("/review/observations/<uuid>/reject")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_reject(uuid: str):
        payload = parse_reject_request(request.get_json(silent=True))
        return run_review_action("reject", uuid, payload, OperationCode.OBSERVATION_REJECTED)

    @v1.put("/review/observations/<uuid>/sensitivity")
    @require_auth
    @require_role(*reviewer_roles)
    @require_current_consent
    def v1_review_sensitivity(uuid: str):
        payload = parse_sensitivity_request(request.get_json(silent=True))
        return run_review_action(
            "set_sensitivity", uuid, payload, OperationCode.OBSERVATION_SENSITIVITY_UPDATED
        )

    @v1.get("/privacy-notice/current")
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

    @v1.post("/uploads/<uuid>/complete")
    @require_auth
    @require_current_consent
    def v1_complete_upload(uuid: str):
        storage_client = get_configured_storage()
        if storage_client is None:
            return jsonify(make_envelope(None, OperationCode.SERVICE_UNAVAILABLE)), 503
        media = process_uploaded_media(
            get_database(),
            storage_client,
            uuid,
            current_user().account_uuid,
        )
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
