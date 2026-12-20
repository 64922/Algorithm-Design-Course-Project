from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.exc import IntegrityError

from app.conversation import service as conversation_service
from app.conversation.errors import (
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
)
from app.conversation.service import MessageSubmission, ensure_utc
from app.database.session import Database

router = APIRouter(tags=["conversations"])


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if len(stripped) > conversation_service.MAX_TITLE_LENGTH:
            raise ValueError(f"会话标题不能超过 {conversation_service.MAX_TITLE_LENGTH} 个字符")
        return stripped


class ConversationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return conversation_service.validate_rename_title(value)


class MessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: str
    content: str
    source: Literal["text", "voice"]

    @field_validator("client_message_id")
    @classmethod
    def _validate_client_message_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("client_message_id 不能为空")
        if len(value) > conversation_service.MAX_CLIENT_MESSAGE_ID_LENGTH:
            limit = conversation_service.MAX_CLIENT_MESSAGE_ID_LENGTH
            raise ValueError(f"client_message_id 不能超过 {limit} 个字符")
        return value

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息内容不能为空")
        return value


class ConversationResponse(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    items: list[ConversationResponse]


class MessageResponse(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    citations: list[object]
    status: str
    feedback: str | None
    created_at: datetime


class MessageListResponse(BaseModel):
    items: list[MessageResponse]


class MessageSubmitResponse(BaseModel):
    message_id: uuid.UUID
    run_id: uuid.UUID
    status: str


def _conversation_payload(conversation: object) -> ConversationResponse:
    return ConversationResponse(
        id=conversation.id,  # type: ignore[attr-defined]
        title=conversation.title,  # type: ignore[attr-defined]
        created_at=ensure_utc(conversation.created_at),  # type: ignore[attr-defined]
        updated_at=ensure_utc(conversation.updated_at),  # type: ignore[attr-defined]
    )


def _message_payload(message: object) -> MessageResponse:
    return MessageResponse(
        id=message.id,  # type: ignore[attr-defined]
        role=message.role,  # type: ignore[attr-defined]
        content=message.content,  # type: ignore[attr-defined]
        citations=list(message.citations or []),  # type: ignore[attr-defined]
        status=message.status,  # type: ignore[attr-defined]
        feedback=message.feedback,  # type: ignore[attr-defined]
        created_at=ensure_utc(message.created_at),  # type: ignore[attr-defined]
    )


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _map_domain_error(error: Exception) -> HTTPException:
    if isinstance(error, ConversationNotFound):
        return HTTPException(status_code=404, detail="会话不存在或已被删除")
    if isinstance(error, ClientMessageConflict):
        return HTTPException(
            status_code=409,
            detail="同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试",
        )
    if isinstance(error, ConversationValidationError):
        return HTTPException(status_code=422, detail=str(error))
    return HTTPException(status_code=500, detail="服务内部错误，请稍后重试")


@router.get(
    "/conversations",
    response_model=ConversationListResponse,
    summary="列出或按标题搜索会话",
)
def list_conversations(
    request: Request, q: str | None = Query(default=None)
) -> ConversationListResponse:
    database = _database(request)
    with database.session() as session:
        items = conversation_service.list_conversations(session, q=q)
        return ConversationListResponse(items=[_conversation_payload(item) for item in items])


@router.post(
    "/conversations",
    status_code=201,
    response_model=ConversationResponse,
    summary="创建独立新会话",
)
def create_conversation(
    request: Request, payload: ConversationCreateRequest | None = None
) -> ConversationResponse:
    database = _database(request)
    title = payload.title if payload is not None else None
    try:
        with database.session() as session:
            conversation = conversation_service.create_conversation(session, title=title)
            return _conversation_payload(conversation)
    except ConversationValidationError as error:
        raise _map_domain_error(error) from error


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
    summary="读取会话详情",
)
def get_conversation(request: Request, conversation_id: uuid.UUID) -> ConversationResponse:
    database = _database(request)
    try:
        with database.session() as session:
            conversation = conversation_service.get_conversation(session, conversation_id)
            return _conversation_payload(conversation)
    except ConversationNotFound as error:
        raise _map_domain_error(error) from error


@router.patch(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
    summary="按标题重命名会话",
)
def rename_conversation(
    request: Request, conversation_id: uuid.UUID, payload: ConversationUpdateRequest
) -> ConversationResponse:
    database = _database(request)
    try:
        with database.session() as session:
            conversation = conversation_service.rename_conversation(
                session, conversation_id, payload.title
            )
            return _conversation_payload(conversation)
    except (ConversationNotFound, ConversationValidationError) as error:
        raise _map_domain_error(error) from error


@router.delete("/conversations/{conversation_id}", status_code=204, summary="删除会话")
def delete_conversation(request: Request, conversation_id: uuid.UUID) -> Response:
    database = _database(request)
    try:
        with database.session() as session:
            conversation_service.delete_conversation(session, conversation_id)
    except ConversationNotFound as error:
        raise _map_domain_error(error) from error
    return Response(status_code=204)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=MessageListResponse,
    summary="按顺序读取会话消息",
)
def list_messages(request: Request, conversation_id: uuid.UUID) -> MessageListResponse:
    database = _database(request)
    try:
        with database.session() as session:
            messages = conversation_service.list_messages(session, conversation_id)
            return MessageListResponse(items=[_message_payload(message) for message in messages])
    except ConversationNotFound as error:
        raise _map_domain_error(error) from error


def _submit_message(
    database: Database, conversation_id: uuid.UUID, payload: MessageCreateRequest
) -> MessageSubmission:
    # 并发重复提交时唯一约束会先于第二次查询拦截，回滚后按幂等语义重读已有消息或执行。
    last_error: IntegrityError | None = None
    for _attempt in range(2):
        try:
            with database.session() as session:
                submission = conversation_service.submit_message(
                    session,
                    conversation_id,
                    client_message_id=payload.client_message_id,
                    content=payload.content,
                    source=payload.source,
                )
                return MessageSubmission(message=submission.message, run=submission.run)
        except IntegrityError as error:
            last_error = error
    assert last_error is not None
    raise last_error


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=202,
    response_model=MessageSubmitResponse,
    summary="提交用户消息并创建执行记录",
)
def submit_message(
    request: Request, conversation_id: uuid.UUID, payload: MessageCreateRequest
) -> MessageSubmitResponse:
    database = _database(request)
    try:
        submission = _submit_message(database, conversation_id, payload)
    except (
        ConversationNotFound,
        ClientMessageConflict,
        ConversationValidationError,
    ) as error:
        raise _map_domain_error(error) from error
    return MessageSubmitResponse(
        message_id=submission.message.id,
        run_id=submission.run.id,
        status=submission.run.status,
    )
