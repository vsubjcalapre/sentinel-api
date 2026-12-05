from __future__ import annotations

import os

import httpx
from flask import Blueprint

from sentinel_api.auth import request_session, require_roles
from sentinel_api.database import DatabaseError
from sentinel_api.errors import AccessDenied, ResourceNotFound
from sentinel_api.features.common import database, get_row, parse_uuid, success
from sentinel_api.operation_codes import OperationCode
from sentinel_api.table_registry import CONTRIBUTOR, REVIEWER, ADMIN

blueprint = Blueprint("ai_analysis", __name__, url_prefix="/api")
GEMINI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent"
)
AI_TEXT_FIELDS = (
    "wildlife_category",
    "claimed_common_name",
    "claimed_scientific_name",
    "description",
    "habitat_notes",
    "behavior_notes",
)


def run_analysis(
    observation_uuid: str,
    account_uuid: str,
    role: str,
    observation_data: dict[str, object] | None = None,
):
    queued = database().call_rpc(
        "queue_ai_analysis",
        {
            "p_observation": observation_uuid,
            "p_account": account_uuid,
            "p_role": role,
        },
    )
    if isinstance(queued, list) and len(queued) == 1:
        queued = queued[0]
    if not isinstance(queued, dict):
        raise RuntimeError("The AI analysis queue returned an invalid result.")
    if queued.get("error") == "not_found":
        raise ResourceNotFound
    if queued.get("error") == "forbidden":
        raise AccessDenied
    if queued.get("should_run") is not True:
        existing = queued.get("analysis")
        status = existing.get("status") if isinstance(existing, dict) else None
        return existing, status in {"completed", "processing"}

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        result = None
        error_message = "AI provider is not configured."
    else:
        observation = observation_data or get_row(
            "observation",
            observation_uuid,
            columns=(
                "wildlife_category,observed_at,claimed_common_name,"
                "claimed_scientific_name,description,habitat_notes,behavior_notes"
            ),
        )
        if not observation:
            raise ResourceNotFound
        details = "\n".join(
            f"{key}: {value}"
            for key, value in observation.items()
            if key in AI_TEXT_FIELDS
            if value is not None
        )
        prompt = (
            "Suggest a possible wildlife species from these field notes. "
            "Return a concise suggestion and confidence. This is decision support "
            "only and must be labeled not verified. Do not claim certainty.\n"
            f"{details}"
        )
        try:
            response = httpx.post(
                GEMINI_ENDPOINT,
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.1,
                        "maxOutputTokens": 256,
                    },
                },
                timeout=1.5,
            )
            response.raise_for_status()
            payload = response.json()
            text = payload["candidates"][0]["content"]["parts"][0]["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty AI response")
            result = {
                "suggestion": text.strip(),
                "label": "AI-assisted suggestion — not verified",
            }
            error_message = None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            result = None
            error_message = "AI provider request failed."

    try:
        completed = database().call_rpc(
            "complete_ai_analysis",
            {
                "p_analysis": queued.get("uuid"),
                "p_result": result,
                "p_error": error_message,
            },
        )
    except DatabaseError:
        raise
    if isinstance(completed, list) and len(completed) == 1:
        completed = completed[0]
    if not isinstance(completed, dict):
        raise RuntimeError("The AI analysis completion returned an invalid result.")
    if completed.get("error") == "not_found":
        raise ResourceNotFound
    return completed, error_message is None


@blueprint.post("/observations/<observation_uuid>/ai/retry")
@require_roles(CONTRIBUTOR, REVIEWER, ADMIN, consent_required=True)
def retry_analysis(observation_uuid: str):
    session = request_session()
    row_uuid = parse_uuid(observation_uuid, "observation_uuid")
    observation = get_row("observation", row_uuid, columns="uuid,created_by")
    if not observation:
        raise ResourceNotFound
    if (
        session.role == CONTRIBUTOR
        and observation.get("created_by") != session.account_uuid
    ):
        raise AccessDenied
    analysis, completed = run_analysis(
        row_uuid,
        session.account_uuid,
        session.role,
    )
    if not completed:
        return success(
            analysis,
            OperationCode.AI_ANALYSIS_FAILED,
            503,
        )
    if isinstance(analysis, dict) and analysis.get("status") == "completed":
        return success(analysis, OperationCode.AI_ANALYSIS_READY)
    return success(analysis, OperationCode.AI_RETRY_QUEUED, 202)
