from __future__ import annotations

import hmac
import os

from flask import Blueprint, request

from sentinel_api.database import DatabaseError
from sentinel_api.errors import AccessDenied, ServiceUnavailable
from sentinel_api.features.common import database, success
from sentinel_api.operation_codes import OperationCode
from sentinel_api.supabase_client import get_supabase

blueprint = Blueprint("retention", __name__, url_prefix="/api/internal")
RETENTION_BATCH_SIZE = 100


@blueprint.get("/retention/purge")
def purge_retention_data():
    expected = os.environ.get("CRON_SECRET", "").strip()
    provided = request.headers.get("Authorization", "")
    token = provided[7:] if provided.lower().startswith("bearer ") else ""
    if not expected or not token or not hmac.compare_digest(
        expected.encode("utf-8"),
        token.encode("utf-8"),
    ):
        raise AccessDenied

    result = database().call_rpc(
        "run_retention_purge_batch",
        {"p_limit": RETENTION_BATCH_SIZE},
    )
    if not isinstance(result, list) or not all(
        isinstance(row, dict) for row in result
    ):
        raise RuntimeError("The retention function returned an invalid result.")
    paths = [
        row["storage_path"]
        for row in result
        if isinstance(row.get("storage_path"), str)
    ]
    if paths:
        bucket_name = os.environ.get("SUPABASE_MEDIA_BUCKET", "").strip()
        if not bucket_name:
            raise ServiceUnavailable
        try:
            get_supabase(require_server_key=True).storage.from_(bucket_name).remove(paths)
        except Exception as error:
            raise DatabaseError("Supabase Storage deletion failed") from error
    return success(
        {"storage_deleted": len(paths), "batch_limit": RETENTION_BATCH_SIZE},
        OperationCode.RETENTION_COMPLETED,
    )
