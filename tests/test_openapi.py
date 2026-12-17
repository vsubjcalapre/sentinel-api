from __future__ import annotations

import re

from app import create_app
from sentinel_api.config import Settings
from sentinel_api.operation_codes import OperationCode

_FLASK_PARAM = re.compile(r"<(?:[^:>]+:)?([^>]+)>")


def _flask_rule_to_openapi_path(rule: str) -> str:
    return _FLASK_PARAM.sub(r"{\1}", rule)


def test_openapi_endpoint_returns_valid_raw_openapi_3_1_without_credentials():
    app = create_app(Settings.from_environment({}))

    response = app.test_client().get("/v1/openapi.json")

    assert response.status_code == 200
    assert response.mimetype == "application/json"

    document = response.get_json()
    assert isinstance(document, dict)
    assert document["openapi"] == "3.1.0"
    assert "data" not in document
    assert "feedback" not in document
    assert document["info"]["title"] == "BioMap Leyte API"
    assert isinstance(document["info"]["version"], str)
    assert document["info"]["version"]


def test_openapi_paths_match_registered_v1_routes_and_exclude_legacy_alias():
    app = create_app(Settings.from_environment({}))
    document = app.test_client().get("/v1/openapi.json").get_json()

    expected_paths: dict[str, set[str]] = {}
    internal_routes: set[str] = set()
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/v1/"):
            continue
        if rule.rule.startswith("/v1/internal/"):
            internal_routes.add(rule.rule)
            continue
        openapi_path = _flask_rule_to_openapi_path(rule.rule)
        methods = {
            method.lower()
            for method in (rule.methods or set())
            if method not in {"HEAD", "OPTIONS"}
        }
        expected_paths.setdefault(openapi_path, set()).update(methods)

    documented_paths = {
        path: {method.lower() for method in operations.keys()}
        for path, operations in document["paths"].items()
    }

    assert documented_paths == expected_paths
    assert "/v1/health" in documented_paths
    assert "/v1/openapi.json" in documented_paths
    assert "/api/health" not in documented_paths
    assert "/v1/internal/retention-purge" not in documented_paths
    assert internal_routes == {"/v1/internal/retention-purge"}


def test_every_documented_operation_has_a_success_schema_and_valid_security_references():
    app = create_app(Settings.from_environment({}))
    document = app.test_client().get("/v1/openapi.json").get_json()
    paths = document["paths"]
    schemas = document["components"]["schemas"]

    # Verify method parity independently from path parity, then validate each
    # operation's successful response and its public/protected designation.
    registered: dict[tuple[str, str], set[str]] = {}
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/v1/") or rule.rule.startswith("/v1/internal/"):
            continue
        path = _flask_rule_to_openapi_path(rule.rule)
        for method in (rule.methods or set()) - {"HEAD", "OPTIONS"}:
            registered.setdefault((path, method.lower()), set()).add(rule.rule)

    documented = {
        (path, method)
        for path, operations in paths.items()
        for method in operations
    }
    assert documented == set(registered)

    protected_operations = {
        ("/v1/reports", "get"),
        ("/v1/uploads", "post"),
        ("/v1/observations", "post"),
        ("/v1/me/observations", "get"),
        ("/v1/me/observations/{uuid}", "get"),
        ("/v1/me/observations/{uuid}", "patch"),
        ("/v1/observations/{uuid}", "patch"),
        ("/v1/observations/{uuid}/withdraw", "post"),
        ("/v1/review/queue", "get"),
        ("/v1/review/observations/{uuid}", "get"),
        ("/v1/review/observations/{uuid}/claim", "post"),
        ("/v1/review/observations/{uuid}/unclaim", "post"),
        ("/v1/review/observations/{uuid}/approve", "post"),
        ("/v1/review/observations/{uuid}/request-changes", "post"),
        ("/v1/review/observations/{uuid}/reject", "post"),
        ("/v1/review/observations/{uuid}/sensitivity", "put"),
        ("/v1/me", "get"),
        ("/v1/me", "patch"),
        ("/v1/me/consent", "post"),
        ("/v1/uploads/{uuid}/complete", "post"),
        ("/v1/me/observations/{uuid}/ai/retry", "post"),
    }
    assert protected_operations <= documented

    for path, operations in paths.items():
        for method, operation in operations.items():
            assert "responses" in operation, f"{method.upper()} {path} has no responses"
            assert "200" in operation["responses"] or "201" in operation["responses"], (
                f"{method.upper()} {path} has no documented successful response"
            )
            # OpenAPI defaults to public access when security is omitted; an
            # explicit empty list has the same meaning. Both are valid.
            if (path, method) in protected_operations:
                assert operation.get("security") == [{"BearerAuth": []}], (
                    f"{method.upper()} {path} must require bearer authentication"
                )
            else:
                assert operation.get("security", []) == [], (
                    f"{method.upper()} {path} must remain public"
                )
            for requirement in operation.get("security", []):
                assert set(requirement) <= set(document["components"]["securitySchemes"])

            for status_code, response_spec in operation["responses"].items():
                if status_code in {"200", "201"}:
                    continue
                error_content = response_spec.get("content", {})
                assert set(error_content) == {"application/json"}, (
                    f"{method.upper()} {path} {status_code} must be JSON"
                )
                assert error_content["application/json"]["schema"] == {
                    "$ref": "#/components/schemas/ErrorResponse"
                }, f"{method.upper()} {path} {status_code} must use ErrorResponse"

            success = operation.get("responses", {}).get("200") or operation["responses"]["201"]
            content = success.get("content", {})
            if path == "/v1/openapi.json":
                assert content["application/json"]["schema"] == {"type": "object"}
                continue
            if "text/csv" in content:
                assert content["text/csv"]["schema"]["type"] == "string"
            json_schema = content.get("application/json", {}).get("schema")
            assert isinstance(json_schema, dict), f"{method.upper()} {path} has no JSON schema"
            assert "$ref" in json_schema, f"{method.upper()} {path} must reference its response schema"
            response_name = json_schema["$ref"].rsplit("/", 1)[-1]
            response_schema = schemas[response_name]
            assert response_schema.get("required") == ["data", "feedback"], (
                f"{method.upper()} {path} response must use the standard envelope"
            )
            assert set(response_schema.get("properties", {})) == {"data", "feedback"}
            assert response_schema["properties"]["feedback"] == {
                "$ref": "#/components/schemas/Feedback"
            }


def test_openapi_components_define_envelope_operation_codes_and_bearer_auth():
    app = create_app(Settings.from_environment({}))
    document = app.test_client().get("/v1/openapi.json").get_json()

    schemas = document["components"]["schemas"]
    assert "Envelope" in schemas
    assert "Feedback" in schemas
    assert "OperationCode" in schemas
    assert "HealthResponse" in schemas
    assert "ErrorResponse" in schemas

    assert set(schemas["OperationCode"]["enum"]) == {code.value for code in OperationCode}

    security_schemes = document["components"]["securitySchemes"]
    assert security_schemes["BearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }

    for schema_name in (
        "WildlifeCategory",
        "TaxonSummary",
        "PublicLocation",
        "PublicObservation",
        "PublicObservationDetail",
        "TaxaListResponse",
        "PublicObservationListResponse",
        "PublicObservationDetailResponse",
        "AiSuggestion",
        "AiAnalysis",
        "AiAnalysisResponse",
    ):
        assert schema_name in schemas

    retry_op = document["paths"]["/v1/me/observations/{uuid}/ai/retry"]["post"]
    assert retry_op["security"] == [{"BearerAuth": []}]
    assert "429" in retry_op["responses"]
    assert "errorMessage" not in schemas["AiAnalysis"]["properties"]

    for public_schema in ("PublicObservation", "PublicObservationDetail"):
        props = schemas[public_schema]["properties"]
        assert "exactLocation" not in props
        assert "createdBy" not in props
        assert "aiAnalysis" not in props


def test_openapi_documents_contributor_observation_lifecycle_contract():
    document = create_app(Settings.from_environment({})).test_client().get(
        "/v1/openapi.json"
    ).get_json()
    paths = document["paths"]
    schemas = document["components"]["schemas"]

    assert {
        "/v1/uploads",
        "/v1/me/observations",
        "/v1/me/observations/{uuid}",
        "/v1/observations/{uuid}/withdraw",
    }.issubset(paths)
    assert {"post"} <= set(paths["/v1/observations"])
    assert {"get", "patch"} <= set(paths["/v1/me/observations/{uuid}"])
    assert {"get", "patch"} <= set(paths["/v1/observations/{uuid}"])

    for schema_name in (
        "ExactLocation",
        "UploadRequest",
        "UploadTicketResponse",
        "CreateObservationRequest",
        "UpdateObservationRequest",
        "ContributorObservation",
        "ContributorObservationResponse",
        "ContributorObservationListResponse",
        "ObservationWithdrawalResponse",
    ):
        assert schema_name in schemas

    submit = paths["/v1/observations"]["post"]
    assert submit["security"] == [{"BearerAuth": []}]
    assert "403" in submit["responses"]
    assert "clientUuid" in schemas["CreateObservationRequest"]["properties"]
    own_observation = schemas["ContributorObservation"]["properties"]
    assert "exactLocation" in own_observation
    assert "aiAnalysis" in own_observation
    assert "exactLocation" not in schemas["PublicObservation"]["properties"]

    legacy_patch = paths["/v1/observations/{uuid}"]["patch"]
    assert "Compatibility alias" in legacy_patch["description"]


def test_openapi_documents_profile_and_consent_contract():
    document = create_app(Settings.from_environment({})).test_client().get("/v1/openapi.json").get_json()
    schemas = document["components"]["schemas"]

    assert schemas["UserProfile"]["required"] == [
        "displayName",
        "role",
        "attributionPreference",
        "consentPolicyVersion",
        "consentRecordedAt",
        "consentCurrent",
    ]
    assert schemas["AttributionPreference"]["enum"] == ["display_name", "anonymous"]
    consent_fields = set(schemas["ConsentRequest"]["properties"])
    assert "consentGivenAt" not in consent_fields
    assert "licenseAcceptedAt" not in consent_fields
    assert document["paths"]["/v1/privacy-notice"]["get"]["security"] == []
    assert "503" in document["paths"]["/v1/privacy-notice"]["get"]["responses"]
    privacy_alias = document["paths"]["/v1/privacy-notice/current"]["get"]
    assert privacy_alias["security"] == []
    assert privacy_alias["description"] == (
        "Compatibility alias for GET /v1/privacy-notice."
    )
    assert "503" in privacy_alias["responses"]
    assert "409" in document["paths"]["/v1/me/consent"]["post"]["responses"]
    retry_403 = document["paths"]["/v1/me/observations/{uuid}/ai/retry"]["post"]["responses"]["403"]
    assert "Not retryable" in retry_403["description"]


def test_openapi_documents_photo_upload_contract():
    app = create_app(Settings.from_environment({}))
    document = app.test_client().get("/v1/openapi.json").get_json()
    schemas = document["components"]["schemas"]
    create = document["paths"]["/v1/uploads"]["post"]
    complete = document["paths"]["/v1/uploads/{uuid}/complete"]["post"]

    assert sum(rule.rule == "/v1/uploads" for rule in app.url_map.iter_rules()) == 1
    assert set(create["responses"]) == {"201", "400", "401", "403", "413", "415", "503"}
    assert set(complete["responses"]) == {"200", "401", "403", "404", "409", "413", "415", "503"}
    assert "Not retryable" in create["responses"]["403"]["description"]
    assert "before adding mediaIds" in create["description"]
    assert schemas["UploadRequest"]["required"] == ["fileType", "fileSize"]
    assert schemas["UploadRequest"]["properties"]["fileSize"]["maximum"] == 10_485_760
    assert schemas["MediaFileType"]["enum"] == ["image/jpeg", "image/png", "image/webp"]
    assert schemas["UploadTicket"]["required"] == ["mediaId", "uploadUrl", "storagePath", "expiresAt"]
    assert OperationCode.UPLOAD_COMPLETED.value in schemas["OperationCode"]["enum"]
    assert "cannot be overwritten" in create["description"]
    assert "inherently single-use" in create["description"]


def test_openapi_documents_reviewer_contract():
    document = create_app(Settings.from_environment({})).test_client().get("/v1/openapi.json").get_json()
    paths = document["paths"]
    schemas = document["components"]["schemas"]

    assert document["info"]["version"] == "1.4.0"
    for action in ("claim", "unclaim", "approve", "request-changes", "reject"):
        operation = paths[f"/v1/review/observations/{{uuid}}/{action}"]["post"]
        assert operation["tags"] == ["Reviewer"]
        assert operation["security"] == [{"BearerAuth": []}]
        assert {"401", "403", "404", "409"}.issubset(operation["responses"])
    sensitivity = paths["/v1/review/observations/{uuid}/sensitivity"]["put"]
    assert sensitivity["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ReviewSensitivityRequest"
    }
    assert "TAXON_REQUIRED" in paths["/v1/review/observations/{uuid}/approve"]["post"]["responses"]["400"]["description"]
    assert "ALREADY_CLAIMED" in paths["/v1/review/observations/{uuid}/claim"]["post"]["responses"]["409"]["description"]
    assert schemas["ReviewRejectRequest"]["required"] == ["reason"]
    assert schemas["ReviewRequestChangesRequest"]["properties"]["reason"]["maxLength"] == 1000


def test_openapi_documents_administrator_reports_contract():
    document = create_app(Settings.from_environment({})).test_client().get(
        "/v1/openapi.json"
    ).get_json()
    report = document["paths"]["/v1/reports"]["get"]
    schemas = document["components"]["schemas"]

    assert report["security"] == [{"BearerAuth": []}]
    assert [parameter["name"] for parameter in report["parameters"]] == [
        "date_from",
        "date_to",
        "format",
    ]
    assert [parameter["required"] for parameter in report["parameters"]] == [
        True,
        True,
        False,
    ]
    assert report["parameters"][2]["schema"]["enum"] == ["json", "csv"]
    assert {"200", "400", "401", "403", "503"} <= set(report["responses"])
    assert report["responses"]["200"]["content"]["text/csv"]["schema"]["type"] == "string"
    assert schemas["ReportSummary"]["required"] == [
        "dateFrom",
        "dateTo",
        "totalContributors",
        "byStatus",
        "byCategory",
        "byMonth",
    ]
    assert schemas["ReportSummary"]["properties"]["totalContributors"] == {
        "type": "integer",
        "minimum": 0,
    }
    assert schemas["ReportCount"]["oneOf"][1]["const"] == "<5"
    assert schemas["ObservationStatus"]["enum"] == [
        "pending", "claimed", "needs_changes", "approved", "rejected", "withdrawn"
    ]
    queue_item = schemas["ReviewObservation"]["properties"]
    assert "contributorName" in queue_item
    assert "createdBy" not in queue_item and "claimedBy" not in queue_item
    assert "exactLocation" in queue_item
