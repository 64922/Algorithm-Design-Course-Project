"""任务图校验错误与错误消息辅助。"""

from __future__ import annotations

from app.agent.errors import error_for


class TaskGraphError(Exception):
    def __init__(
        self, code: str, message: str | None = None, *, task_id: str | None = None
    ) -> None:
        info = error_for(code)
        self.code = code
        self.message = message or info.message
        self.task_id = task_id
        super().__init__(f"{self.code}: {self.message}")

    def to_error_payload(self) -> dict[str, object]:
        info = error_for(self.code)
        return {
            "code": self.code,
            "message": self.message or info.message,
            "retryable": info.retryable,
        }


def info_message(code: str) -> str:
    return error_for(code).message


__all__ = ["TaskGraphError", "info_message"]
