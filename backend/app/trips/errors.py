from __future__ import annotations


class TripError(Exception):
    """出行计划与乘车人领域错误基类。"""


class PassengerNotFound(TripError):
    """乘车人不存在。"""


class PassengerValidationError(TripError, ValueError):
    """乘车人输入不合法。"""


class TripNotFound(TripError):
    """出行计划不存在。"""


class TripValidationError(TripError, ValueError):
    """出行计划内容不合法。"""


class TripRevisionConflict(TripError):
    """保存计划时的期望版本已过期。"""

    def __init__(self, expected_revision: int, current_revision: int) -> None:
        self.expected_revision = expected_revision
        self.current_revision = current_revision
        super().__init__(
            f"行程计划版本冲突：期望版本 {expected_revision}，当前版本 {current_revision}"
        )
