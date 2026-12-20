from __future__ import annotations

import uuid

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_STATUS_MESSAGES: dict[int, tuple[str, str, bool]] = {
    400: ("BAD_REQUEST", "请求不合法", False),
    404: ("NOT_FOUND", "接口不存在", False),
    405: ("METHOD_NOT_ALLOWED", "请求方法不被允许", False),
    409: ("CONFLICT", "请求与当前状态冲突", False),
    422: ("VALIDATION_ERROR", "请求参数不合法", False),
    500: ("INTERNAL_ERROR", "服务内部错误，请稍后重试", True),
    503: ("SERVICE_UNAVAILABLE", "依赖服务暂不可用，请稍后重试", True),
}


def request_id_for(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if isinstance(request_id, str) and request_id:
        return request_id
    generated = uuid.uuid4().hex
    request.state.request_id = generated
    return generated


def error_body(code: str, message: str, retryable: bool, request_id: str) -> dict[str, object]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
            "request_id": request_id,
        }
    }


def error_response(
    request: Request,
    status_code: int,
    *,
    code: str | None = None,
    message: str | None = None,
    retryable: bool | None = None,
) -> JSONResponse:
    default_code, default_message, default_retryable = _STATUS_MESSAGES.get(
        status_code,
        ("HTTP_ERROR", "请求处理失败", False),
    )
    payload = error_body(
        code or default_code,
        message or default_message,
        default_retryable if retryable is None else retryable,
        request_id_for(request),
    )
    return JSONResponse(status_code=status_code, content=payload)


def validation_error_message(exc: RequestValidationError) -> str:
    details: list[str] = []
    for error in exc.errors():
        location = ".".join(
            str(part) for part in error.get("loc", ()) if part not in ("body", "query", "path")
        )
        field = location or "请求参数"
        error_type = str(error.get("type", ""))
        raw_message = str(error.get("msg", "")).strip()
        if error_type == "extra_forbidden":
            detail = f"包含未知字段：{field}"
        elif error_type == "missing":
            detail = f"缺少必填字段：{field}"
        elif error_type in ("uuid_parsing", "uuid_type"):
            detail = f"参数 {field} 格式不合法"
        elif error_type in ("literal_error", "enum"):
            detail = f"参数 {field} 取值不合法"
        elif error_type == "json_invalid":
            detail = "请求体不是合法 JSON"
        else:
            cleaned = raw_message.removeprefix("Value error, ").removeprefix(
                "Assertion failed, "
            )
            if any("\u4e00" <= char <= "\u9fff" for char in cleaned):
                detail = cleaned
            else:
                detail = f"参数 {field} 不合法"
        if detail not in details:
            details.append(detail)
        if len(details) >= 3:
            break
    if not details:
        return "请求参数不合法"
    return "请求参数不合法：" + "；".join(details)


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    default_code, default_message, default_retryable = _STATUS_MESSAGES.get(
        exc.status_code,
        ("HTTP_ERROR", "请求处理失败", False),
    )
    detail = exc.detail if isinstance(exc.detail, str) else None
    if detail in (None, "", "Not Found", "Method Not Allowed"):
        message = default_message
    else:
        message = detail
    return error_response(
        request,
        exc.status_code,
        code=default_code,
        message=message,
        retryable=default_retryable,
    )
