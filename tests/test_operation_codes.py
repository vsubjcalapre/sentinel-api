from __future__ import annotations

from sentinel_api.envelope import make_envelope
from sentinel_api.operation_codes import OPERATION_MESSAGES, OperationCode

EXPECTED_V1_1_DOMAIN_CODES = {
    # Onboarding & Profile
    "PRIVACY_NOTICE_OK",
    "PROFILE_OK",
    "PROFILE_UPDATED",
    "CONSENT_RECORDED",
    # Public & Contributor
    "TAXA_LISTED",
    "OBSERVATIONS_LISTED",
    "OBSERVATION_OK",
    "UPLOAD_URL_ISSUED",
    "OBSERVATION_SUBMITTED",
    "OBSERVATION_UPDATED",
    "OBSERVATION_WITHDRAWN",
    "AI_ANALYSIS_COMPLETED",
    # Review & Sensitivity
    "REVIEW_QUEUE_LISTED",
    "OBSERVATION_CLAIMED",
    "OBSERVATION_UNCLAIMED",
    "OBSERVATION_APPROVED",
    "OBSERVATION_CHANGES_REQUESTED",
    "OBSERVATION_REJECTED",
    "OBSERVATION_SENSITIVITY_UPDATED",
    # Reports & Retention
    "REPORT_GENERATED",
    "RETENTION_PURGE_COMPLETED",
    # Domain validation & conflict errors
    "VALIDATION_ERROR",
    "CONFLICT",
    "UNSUPPORTED_MEDIA_TYPE",
    "MEDIA_NOT_READY",
    "AI_ANALYSIS_UNAVAILABLE",
    "SELF_CLAIM_NOT_ALLOWED",
    "ALREADY_CLAIMED",
    "CLAIM_REQUIRED",
    "INVALID_STATUS_TRANSITION",
    "TAXON_REQUIRED",
    "REASON_REQUIRED",
}


def test_all_v1_1_domain_operation_codes_are_registered():
    registered = {code.name for code in OperationCode}
    missing = EXPECTED_V1_1_DOMAIN_CODES - registered
    assert not missing, f"Missing OperationCode members: {sorted(missing)}"

    for code in OperationCode:
        assert code.value == code.name


def test_every_operation_code_has_a_plain_client_facing_message():
    assert set(OPERATION_MESSAGES.keys()) == set(OperationCode)
    for code, message in OPERATION_MESSAGES.items():
        assert isinstance(message, str)
        assert message.strip(), f"Empty message for {code.name}"
        assert message.endswith("."), f"Message for {code.name} should end with a period"


def test_envelope_uses_registered_domain_operation_code_and_message():
    envelope = make_envelope(
        {"uuid": "11111111-1111-4111-8111-111111111111"},
        OperationCode.OBSERVATION_SUBMITTED,
    )
    assert envelope == {
        "data": {"uuid": "11111111-1111-4111-8111-111111111111"},
        "feedback": {
            "opCode": "OBSERVATION_SUBMITTED",
            "message": OPERATION_MESSAGES[OperationCode.OBSERVATION_SUBMITTED],
        },
    }
