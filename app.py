from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Flask, request

from sentinel_api.config import Settings
from sentinel_api.envelope import make_envelope
from sentinel_api.errors import register_error_handlers
from sentinel_api.jwt_verifier import SessionVerifier
from sentinel_api.operation_codes import OperationCode


def create_app(
    settings: Settings | None = None,
    *,
    verifier: SessionVerifier | None = None,
    db: object | None = None,
) -> Flask:
    app = Flask(__name__)
    app_settings = settings or Settings.from_environment()
    app.config["SETTINGS"] = app_settings
    app.config["CORS_ALLOWED_ORIGINS"] = app_settings.cors_allowed_origins
    app.config["SESSION_VERIFIER"] = verifier
    app.config["DATABASE"] = db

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

        return make_envelope({"status": "ok"}, OperationCode.HEALTH_OK)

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
