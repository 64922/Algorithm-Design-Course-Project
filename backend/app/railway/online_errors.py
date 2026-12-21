"""在线铁路查询的脱敏错误分类与公开错误对象。

所有消息均为固定中文文案，不包含上游响应正文、请求 URL、凭据或异常栈。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class OnlineRailwayError(Exception):
    """已脱敏的在线查询失败；调用方据此映射工具错误与来源降级状态。"""

    def __init__(
        self,
        *,
        code: str,
        category: str,
        retryable: bool,
        message: str,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.category = category
        self.retryable = retryable
        self.message = message

    def __str__(self) -> str:
        return self.code

    def __repr__(self) -> str:
        return (
            f"OnlineRailwayError(code={self.code!r}, category={self.category!r}, "
            f"retryable={self.retryable!r})"
        )


OnlineFailureCallback = Callable[[OnlineRailwayError], None]

NO_DATA_CATEGORY = "NO_DATA"
CANCELLED_CATEGORY = "CANCELLED"


def not_configured_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_NOT_CONFIGURED",
        category="AUTH_MISSING",
        retryable=False,
        message="在线铁路查询未配置凭据，请检查后端配置后重试",
    )


def cancelled_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_CANCELLED",
        category=CANCELLED_CATEGORY,
        retryable=False,
        message="在线铁路查询已取消",
    )


def timeout_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_TIMEOUT",
        category="TIMEOUT",
        retryable=True,
        message="在线铁路查询超时，请稍后重试或经同意后切换到本地模拟数据",
    )


def network_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_NETWORK_ERROR",
        category="NETWORK_ERROR",
        retryable=True,
        message="在线铁路查询网络连接失败，请稍后重试或经同意后切换到本地模拟数据",
    )


def malformed_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_MALFORMED_RESPONSE",
        category="MALFORMED_RESPONSE",
        retryable=False,
        message="在线铁路查询响应格式异常，请稍后重试或经同意后切换到本地模拟数据",
    )


def response_too_large_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_RESPONSE_TOO_LARGE",
        category="RESPONSE_TOO_LARGE",
        retryable=False,
        message="在线铁路查询响应超出大小限制，已中止请求",
    )


def no_data_error() -> OnlineRailwayError:
    return OnlineRailwayError(
        code="RAILWAY_NO_DATA",
        category=NO_DATA_CATEGORY,
        retryable=False,
        message="在线查询没有数据",
    )


_JISU_STATUS_ERRORS: dict[str, tuple[str, str, bool, str]] = {
    # status -> (code, category, retryable, message)
    "101": (
        "RAILWAY_AUTH_ERROR",
        "AUTH_MISSING",
        False,
        "在线铁路查询凭据缺失或无效，请检查后端配置",
    ),
    "102": (
        "RAILWAY_AUTH_ERROR",
        "AUTH_EXPIRED",
        False,
        "在线铁路查询凭据已过期，请检查后端配置",
    ),
    "103": (
        "RAILWAY_AUTH_ERROR",
        "PERMISSION_DENIED",
        False,
        "在线铁路查询凭据无请求权限，请检查后端配置",
    ),
    "104": (
        "RAILWAY_QUOTA_EXHAUSTED",
        "QUOTA_EXHAUSTED",
        False,
        "在线铁路查询额度已用尽，请联系配置方或经同意后切换到本地模拟数据",
    ),
    "105": (
        "RAILWAY_AUTH_ERROR",
        "IP_BLOCKED",
        False,
        "在线铁路查询当前网络被限制访问",
    ),
    "106": (
        "RAILWAY_RATE_LIMITED",
        "RATE_LIMITED",
        True,
        "在线铁路查询请求过于频繁，请稍后重试",
    ),
    "107": (
        "RAILWAY_MAINTENANCE",
        "MAINTENANCE",
        False,
        "在线铁路查询服务维护中，请稍后重试或经同意后切换到本地模拟数据",
    ),
    "108": (
        "RAILWAY_SERVICE_UNAVAILABLE",
        "DISABLED",
        False,
        "在线铁路查询服务已停用，请稍后重试或经同意后切换到本地模拟数据",
    ),
    "201": (
        "RAILWAY_INVALID_REQUEST",
        "INVALID_PARAMS",
        False,
        "在线铁路查询参数不完整，请补充查询条件",
    ),
    "202": (
        "RAILWAY_INVALID_REQUEST",
        "INVALID_PARAMS",
        False,
        "在线铁路查询出发地或到达地不完整，请补充查询条件",
    ),
}


def error_from_jisu_status(status: object) -> OnlineRailwayError | None:
    key = str(status).strip()
    if key in {"0", "200"}:
        return None
    if key == "203":
        return no_data_error()
    mapped = _JISU_STATUS_ERRORS.get(key)
    if mapped is not None:
        code, category, retryable, message = mapped
        return OnlineRailwayError(
            code=code, category=category, retryable=retryable, message=message
        )
    if not key:
        return malformed_error()
    return OnlineRailwayError(
        code="RAILWAY_SERVICE_UNAVAILABLE",
        category="UNKNOWN",
        retryable=False,
        message="在线铁路查询返回未识别的业务状态，请稍后重试",
    )


def error_from_http_status(http_status: int) -> OnlineRailwayError:
    if http_status in (401, 403):
        return OnlineRailwayError(
            code="RAILWAY_AUTH_ERROR",
            category="PERMISSION_DENIED",
            retryable=False,
            message="在线铁路查询凭据无效或权限不足，请检查后端配置",
        )
    if http_status == 429:
        return OnlineRailwayError(
            code="RAILWAY_RATE_LIMITED",
            category="RATE_LIMITED",
            retryable=True,
            message="在线铁路查询请求过于频繁，请稍后重试",
        )
    if http_status >= 500:
        return OnlineRailwayError(
            code="RAILWAY_SERVICE_UNAVAILABLE",
            category="SERVER_ERROR",
            retryable=True,
            message="在线铁路查询服务暂不可用，请稍后重试或经同意后切换到本地模拟数据",
        )
    return OnlineRailwayError(
        code="RAILWAY_INVALID_REQUEST",
        category="INVALID_PARAMS",
        retryable=False,
        message="在线铁路查询请求未被接受，请检查查询条件",
    )


def is_cancelled(error: OnlineRailwayError) -> bool:
    return error.category == CANCELLED_CATEGORY


def is_no_data(error: OnlineRailwayError) -> bool:
    return error.category == NO_DATA_CATEGORY


def status_for_error(error: OnlineRailwayError) -> str:
    """在线错误映射工具信封状态：取消/畸形/请求不合法为 FAILED，其余为 UNAVAILABLE。"""

    if error.code in {
        "RAILWAY_CANCELLED",
        "RAILWAY_MALFORMED_RESPONSE",
        "RAILWAY_RESPONSE_TOO_LARGE",
        "RAILWAY_INVALID_REQUEST",
    }:
        return "FAILED"
    return "UNAVAILABLE"


def sanitize_failure_payload(value: dict[str, Any], *, max_chars: int = 800) -> dict[str, Any]:
    """有界脱敏只读查询参数：仅保留短标量/字符串列表，拒绝任何疑似敏感键。"""

    sensitive = ("appkey", "appcode", "token", "secret", "password", "authorization", "key")
    out: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or any(word in key.lower() for word in sensitive):
            continue
        if isinstance(item, (bool, int, float)) or item is None:
            out[key] = item
        elif isinstance(item, str):
            out[key] = item[:120]
        elif isinstance(item, list) and all(isinstance(part, str) for part in item):
            out[key] = [part[:120] for part in item[:10]]
    if len(str(out)) > max_chars:
        trimmed: dict[str, Any] = {}
        for key, item in out.items():
            trimmed[key] = item
            if len(str(trimmed)) > max_chars:
                trimmed.pop(key)
                break
        out = trimmed
    return out


__all__ = [
    "CANCELLED_CATEGORY",
    "NO_DATA_CATEGORY",
    "OnlineFailureCallback",
    "OnlineRailwayError",
    "cancelled_error",
    "error_from_http_status",
    "error_from_jisu_status",
    "is_cancelled",
    "is_no_data",
    "malformed_error",
    "network_error",
    "no_data_error",
    "not_configured_error",
    "response_too_large_error",
    "sanitize_failure_payload",
    "status_for_error",
    "timeout_error",
]
