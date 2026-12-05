from __future__ import annotations

import hmac
import os

from flask import Flask, request

from sentinel_api.config import Settings
from sentinel_api.database import DatabaseError
from sentinel_api.errors import register_error_handlers
from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OperationCode
from sentinel_api.supabase_client import get_supabase
from sentinel_api.database import SupabaseDatabase

WEB_PROXY_HEADER = "X-Code-Name-Web-Proxy-Key"
API_PROXY_HEADER = "X-Code-Name-Api-Proxy-Key"


def create_app(
    settings: Settings | None = None,
    *,
    database: SupabaseDatabase | None = None,
    session_verifier=None,
) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
    app_settings = settings or Settings.from_environment()
    app.config["CORS_ALLOWED_ORIGINS"] = app_settings.cors_allowed_origins
    app.config["DATABASE"] = database or SupabaseDatabase()
    if session_verifier is not None:
        app.config["SESSION_VERIFIER"] = session_verifier

    register_error_handlers(app)

    @app.before_request
    def require_web_proxy_key():
        if (
            request.endpoint != "health"
            and not request.headers.get("Origin")
            and not request.headers.get(WEB_PROXY_HEADER)
        ):
            return None

        expected_key = os.environ.get("CODE_NAME_WEB_PROXY_KEY", "").strip()
        if not expected_key and not os.environ.get("VERCEL_ENV", "").strip():
            return None

        provided_key = request.headers.get(WEB_PROXY_HEADER, "")
        if expected_key and hmac.compare_digest(
            expected_key.encode("utf-8"),
            provided_key.encode("utf-8"),
        ):
            return None
        return make_envelope(None, OperationCode.WEB_PROXY_FORBIDDEN), 403

    @app.after_request
    def apply_cors(response):
        api_proxy_key = os.environ.get("CODE_NAME_API_PROXY_KEY", "").strip()
        if api_proxy_key:
            response.headers[API_PROXY_HEADER] = api_proxy_key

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

    @app.route(
        "/api/health",
        methods=["GET", "OPTIONS"],
        provide_automatic_options=False,
    )
    def health():
        if request.method == "OPTIONS":
            origin = request.headers.get("Origin")
            if origin not in app.config["CORS_ALLOWED_ORIGINS"]:
                return (
                    make_envelope(None, OperationCode.CORS_ORIGIN_DENIED),
                    403,
                )
            return make_envelope(None, OperationCode.CORS_PREFLIGHT_OK)

        try:
            get_supabase(require_server_key=True).table("privacy_notice").select(
                "id"
            ).limit(1).execute()
        except Exception as error:
            raise DatabaseError("Supabase health query failed") from error

        return make_envelope({"status": "ok"}, OperationCode.HEALTH_OK)

    from sentinel_api.features.ai_analysis import blueprint as ai_blueprint
    from sentinel_api.features.media import blueprint as media_blueprint
    from sentinel_api.features.observations import blueprint as observations_blueprint
    from sentinel_api.features.profile import blueprint as profile_blueprint
    from sentinel_api.features.public_exploration import (
        blueprint as public_exploration_blueprint,
    )
    from sentinel_api.features.reports import blueprint as reports_blueprint
    from sentinel_api.features.retention import blueprint as retention_blueprint
    from sentinel_api.features.reviews import blueprint as reviews_blueprint
    from sentinel_api.features.sync import blueprint as sync_blueprint

    for blueprint in (
        ai_blueprint,
        media_blueprint,
        observations_blueprint,
        profile_blueprint,
        public_exploration_blueprint,
        reports_blueprint,
        retention_blueprint,
        reviews_blueprint,
        sync_blueprint,
    ):
        app.register_blueprint(blueprint)

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
