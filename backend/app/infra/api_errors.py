from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse


CODES = {400: "INVALID_REQUEST", 401: "AUTHENTICATION_REQUIRED", 403: "ACCESS_DENIED",
         404: "NOT_FOUND", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE", 422: "VALIDATION_FAILED",
         429: "RATE_LIMITED", 500: "INTERNAL_ERROR", 503: "SERVICE_UNAVAILABLE"}


def api_error(request: Request, status: int, detail, *, headers=None):
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(status_code=status, headers=headers, content=jsonable_encoder({
        "code": CODES.get(status, "REQUEST_FAILED"),
        "message": detail if isinstance(detail, str) else "请求内容校验失败",
        "request_id": request_id,
        "details": detail if not isinstance(detail, str) else None,
        "detail": detail,
    }))
