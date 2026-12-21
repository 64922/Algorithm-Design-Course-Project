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
    "UNKNOWN_TOOL": ErrorInfo(
        code="UNKNOWN_TOOL",
        message="请求的工具不在允许清单中",
        retryable=False,
    ),
    "TOOL_NOT_AVAILABLE": ErrorInfo(
        code="TOOL_NOT_AVAILABLE",
        message="该工具能力尚未交付或当前不可用",
        retryable=False,
    ),
    "DUPLICATE_TASK_ID": ErrorInfo(
        code="DUPLICATE_TASK_ID",
        message="任务 ID 重复，已拒绝执行",
        retryable=False,
    ),
    "MISSING_DEPENDENCY": ErrorInfo(
        code="MISSING_DEPENDENCY",
        message="任务依赖的任务不存在",
        retryable=False,
    ),
    "DEPENDENCY_CYCLE": ErrorInfo(
        code="DEPENDENCY_CYCLE",
        message="任务依赖存在环路，已拒绝执行",
        retryable=False,
    ),
    "UNDECLARED_DEPENDENCY": ErrorInfo(
        code="UNDECLARED_DEPENDENCY",
        message="任务引用了未声明依赖的输出",
        retryable=False,
    ),
    "INVALID_REFERENCE": ErrorInfo(
        code="INVALID_REFERENCE",
        message="任务依赖引用格式不合法",
        retryable=False,
    ),
    "INVALID_PARAMS": ErrorInfo(
        code="INVALID_PARAMS",
        message="工具参数不符合契约",
        retryable=False,
    ),
    "FORBIDDEN_CONTEXT_PARAMETER": ErrorInfo(
        code="FORBIDDEN_CONTEXT_PARAMETER",
        message="任务参数不得传入会话、执行、授权或确认上下文",
        retryable=False,
    ),
    "UNAUTHORIZED_OBJECT": ErrorInfo(
        code="UNAUTHORIZED_OBJECT",
        message="目标对象不属于当前会话或执行上下文",
        retryable=False,
    ),
    "REVISION_CONFLICT": ErrorInfo(
        code="REVISION_CONFLICT",
        message="对象版本已变化，请刷新后重试",
        retryable=True,
    ),
    "DEPENDENCY_FAILED": ErrorInfo(
        code="DEPENDENCY_FAILED",
        message="前置任务未成功，已跳过",
        retryable=False,
    ),
    "TOOL_EXECUTION_FAILED": ErrorInfo(
        code="TOOL_EXECUTION_FAILED",
        message="工具执行失败，请稍后重试",
        retryable=True,
    ),
    "TOOL_PLAN_REJECTED": ErrorInfo(
        code="TOOL_PLAN_REJECTED",
        message="工具计划未通过后端校验，未执行",
        retryable=False,
    ),
    "TOOL_DEPENDENCY_UNAVAILABLE": ErrorInfo(
        code="TOOL_DEPENDENCY_UNAVAILABLE",
        message="工具依赖暂不可用，未执行工具，请稍后重试",
        retryable=True,
    ),
    "WRITE_REPLAY_FORBIDDEN": ErrorInfo(
        code="WRITE_REPLAY_FORBIDDEN",
        message="编辑、重新生成或重试不会重放写操作",
        retryable=False,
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


class KnowledgeAskUnavailable(Exception):
    """知识页模型依赖不可用，由接口层转换为 503 中文错误体。"""

    def __init__(self, message: str, code: str = "DEEPSEEK_UNAVAILABLE") -> None:
        super().__init__(code)
        self.message = message
        self.code = code
