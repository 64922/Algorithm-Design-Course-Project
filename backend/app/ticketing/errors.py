"""票务领域错误与状态码（不含 agent/api 依赖）。"""

from __future__ import annotations


class TicketingError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        latest_revision: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.latest_revision = latest_revision


class TicketValidationError(TicketingError):
    def __init__(self, message: str, code: str = "INVALID_PARAMS") -> None:
        super().__init__(code, message, retryable=False)


class BookingAuthorizationError(TicketingError):
    def __init__(self, message: str) -> None:
        super().__init__("UNAUTHORIZED_OBJECT", message, retryable=False)


class BookingNotFoundError(TicketingError):
    def __init__(self, message: str = "行程计划不存在或已被删除") -> None:
        super().__init__("NO_RESULT", message, retryable=False)


class BookingRevisionConflict(TicketingError):
    def __init__(self, expected: int, latest: int) -> None:
        super().__init__(
            "REVISION_CONFLICT",
            f"行程计划版本冲突：期望版本 {expected}，当前最新 revision 为 {latest}",
            retryable=True,
            latest_revision=latest,
        )
        self.expected_revision = expected


class OrderNotFoundError(TicketingError):
    def __init__(self, message: str = "订单不存在或已被删除") -> None:
        super().__init__("NO_RESULT", message, retryable=False)


class InvalidPassengerError(TicketingError):
    def __init__(self, message: str = "所选乘车人不属于当前计划或乘车人无效") -> None:
        super().__init__("INVALID_PASSENGERS", message, retryable=False)


class ResultSetError(TicketingError):
    """结果集缺失、过期、越权或选项不属于当前结果集。"""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(code, message, retryable=retryable)


class QuoteConditionError(TicketingError):
    """价格、余量、来源或库存等报价条件不可用或已变化。"""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(code, message, retryable=retryable)


class OrderDataError(TicketingError):
    def __init__(self, message: str = "订单或票据快照数据无效") -> None:
        super().__init__("ORDER_INVALID", message, retryable=False)


__all__ = [
    "BookingAuthorizationError",
    "BookingNotFoundError",
    "BookingRevisionConflict",
    "InvalidPassengerError",
    "OrderDataError",
    "OrderNotFoundError",
    "QuoteConditionError",
    "ResultSetError",
    "TicketValidationError",
    "TicketingError",
]
