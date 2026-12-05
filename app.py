from __future__ import annotations

import os

from flask import Flask, request

from sentinel_api.config import Settings
from sentinel_api.database import DatabaseError
from sentinel_api.errors import register_error_handlers
from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OperationCode
from sentinel_api.supabase_client import get_supabase


def create_app(settings: Settings | None = None) -> Flask:
    app = Flask(__name__)
    app_settings = settings or Settings.from_environment()
    app.config["CORS_ALLOWED_ORIGINS"] = app_settings.cors_allowed_origins

    register_error_handlers(app)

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

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
