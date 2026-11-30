"""One error shape for every API response: {"error": {code, message, fields?, request_id}}."""

from __future__ import annotations

from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_handler

from core.exceptions import BusinessError
from core.middleware import current_request_id

_STATUS = {
    "not_found": 404,
    "insufficient_funds": 409,
    "insufficient_tokens": 409,
    "position_taken": 409,
    "invalid_transition": 409,
    "key_reused": 409,
}


def _body(code: str, message: str, fields=None) -> dict:
    error = {"code": code, "message": message, "request_id": current_request_id()}
    if fields:
        error["fields"] = fields
    return {"error": error}


def exception_handler(exc, context):
    if isinstance(exc, BusinessError):
        return Response(
            _body(exc.code, exc.message, getattr(exc, "errors", None)), status=_STATUS.get(exc.code, 400)
        )
    response = drf_handler(exc, context)
    if response is None:
        return None  # unexpected errors become a plain 500 without internal detail
    if isinstance(exc, ValidationError):
        response.data = _body("validation_error", "Check the highlighted fields.", response.data)
    else:
        detail = response.data.get("detail", "Request failed.") if isinstance(response.data, dict) else str(exc)
        response.data = _body(getattr(detail, "code", "error"), str(detail))
    return response
