from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    message: str
    retryable: bool

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }


ERRORS: dict[str, ErrorInfo] = {
    "DEEPSEEK_NOT_CONFIGURED": ErrorInfo(
        code="DEEPSEEK_NOT_CONFIGURED",
        message="尚未配置 DeepSeek 凭据，请检查后端配置后重试",
        retryable=False,
    ),
    "DEEPSEEK_AUTH_ERROR": ErrorInfo(
        code="DEEPSEEK_AUTH_ERROR",
        message="DeepSeek 凭据无效或权限不足，请检查配置",
        retryable=False,
    ),
    "DEEPSEEK_TIMEOUT": ErrorInfo(
        code="DEEPSEEK_TIMEOUT",
        message="模型响应超时，请稍后重试",
        retryable=True,
    ),
    "DEEPSEEK_RATE_LIMITED": ErrorInfo(
        code="DEEPSEEK_RATE_LIMITED",
        message="模型请求过于频繁，请稍后重试",
        retryable=True,
    ),
    "DEEPSEEK_UNAVAILABLE": ErrorInfo(
        code="DEEPSEEK_UNAVAILABLE",
        message="暂时无法连接模型服务，请稍后重试",
        retryable=True,
    ),
    "INTERRUPTED": ErrorInfo(
        code="INTERRUPTED",
        message="上次执行因服务中断而结束，请重新发送消息",
        retryable=True,
    ),
}

DEFAULT_ERROR_CODE = "DEEPSEEK_UNAVAILABLE"


def error_for(code: str) -> ErrorInfo:
    known = ERRORS.get(code)
    if known is not None:
        return known
    fallback = ERRORS[DEFAULT_ERROR_CODE]
    return ErrorInfo(code=code, message=fallback.message, retryable=fallback.retryable)


class ModelFailure(Exception):
    """已脱敏的模型调用失败，仅携带可公开的错误信息。"""

    def __init__(self, info: ErrorInfo) -> None:
        super().__init__(info.code)
        self.info = info
