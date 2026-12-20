from __future__ import annotations


class ConversationError(Exception):
    """会话领域错误基类。"""


class ConversationNotFound(ConversationError):
    """会话或会话私有记录不存在。"""


class ConversationValidationError(ConversationError, ValueError):
    """会话输入不合法。"""


class ClientMessageConflict(ConversationError):
    """同一会话内客户端消息 ID 被复用于不同内容。"""


class StateValidationError(ConversationValidationError):
    """会话状态结构化 JSON 校验失败。"""


class MessageSubmissionStateError(ConversationError):
    """消息缺少配对的执行记录。"""
