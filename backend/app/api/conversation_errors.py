"""会话/分支领域错误到 HTTP 错误的共享映射。"""

from __future__ import annotations

from fastapi import HTTPException

from app.conversation.errors import (
    BranchConflict,
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
    MessageNotFound,
)


def conversation_http_error(error: Exception) -> HTTPException:
    if isinstance(error, ConversationNotFound):
        return HTTPException(status_code=404, detail="会话不存在或已被删除")
    if isinstance(error, MessageNotFound):
        return HTTPException(status_code=404, detail="消息不存在或不属于当前会话")
    if isinstance(error, (ClientMessageConflict, BranchConflict)):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, ConversationValidationError):
        return HTTPException(status_code=422, detail=str(error))
    return HTTPException(status_code=500, detail="服务内部错误，请稍后重试")


__all__ = ["conversation_http_error"]
