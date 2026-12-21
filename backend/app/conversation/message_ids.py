"""助手消息确定性 client_message_id 约定，供执行、分支与上下文读取共享。"""

from __future__ import annotations

import uuid

ASSISTANT_CLIENT_PREFIX = "assistant:"


def assistant_client_message_id(run_id: uuid.UUID) -> str:
    return f"{ASSISTANT_CLIENT_PREFIX}{run_id}"


__all__ = ["ASSISTANT_CLIENT_PREFIX", "assistant_client_message_id"]
