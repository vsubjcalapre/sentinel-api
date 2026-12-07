from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Blueprint, Flask, jsonify, request

from sentinel_api.config import Settings
from sentinel_api.database import SupabaseDatabase
from sentinel_api.envelope import make_envelope
from sentinel_api.errors import register_error_handlers
from sentinel_api.jwt_verifier import SessionVerifier
from sentinel_api.openapi import build_openapi_spec
from sentinel_api.operation_codes import OperationCode
from sentinel_api.public_exploration import (
    DEFAULT_OBSERVATIONS_LIMIT,
    DEFAULT_TAXA_LIMIT,
    get_public_observation_detail,
    list_public_observations,
    list_public_taxa,
    parse_observation_filters,
    parse_pagination,
)
from sentinel_api.storage import SupabaseStorage


def create_app(
    settings: Settings | None = None,
    *,
    verifier: SessionVerifier | None = None,
    db: object | None = None,
    storage: object | None = None,
) -> Flask:
    app = Flask(__name__)
    app_settings = settings or Settings.from_environment()
    app.config["SETTINGS"] = app_settings
    app.config["CORS_ALLOWED_ORIGINS"] = app_settings.cors_allowed_origins
    app.config["SESSION_VERIFIER"] = verifier
    app.config["DATABASE"] = db
    app.config["STORAGE"] = storage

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
