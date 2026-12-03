from __future__ import annotations

from typing import Any

from sentinel_api.operation_codes import OPERATION_MESSAGES, OperationCode


def make_envelope(data: Any, op_code: OperationCode) -> dict[str, object]:
    return {
        "data": data,
        "feedback": {
            "opCode": op_code.value,
            "message": OPERATION_MESSAGES[op_code],
        },
    }
