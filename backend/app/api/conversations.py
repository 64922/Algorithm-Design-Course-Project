from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, field_validator

from app.api.conversation_errors import conversation_http_error
from app.api.trip_support import railway_of, trip_canvas
from app.conversation import service as conversation_service
from app.conversation.dto import ConversationDetail, ConversationRecord, MessageRecord
from app.conversation.errors import (
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
    MessageNotFound,
)
from app.conversation.state import update_conversation_state
from app.conversation.trip_binding import RESUME_BASELINE_KEY, resume_baseline_payload
from app.database.session import Database
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError

router = APIRouter(tags=["conversations"])


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    trip_id: uuid.UUID | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str | None) -> str | None:
        return conversation_service.validate_create_title(value)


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
    canvas: dict[str, Any] | None = None
    write_guard: bool = False

    @field_validator("client_message_id")
    @classmethod
    def _validate_client_message_id(cls, value: str) -> str:
        return conversation_service.validate_client_message_id(value)

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        return conversation_service.validate_message_content(value)


class ConversationResponse(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class ConversationStateResponse(BaseModel):
    focus: dict[str, Any]
    slots: dict[str, Any]
    summary: str | None
    result_refs: list[dict[str, Any]]
    revision: int


class ConversationDetailResponse(ConversationResponse):
    state: ConversationStateResponse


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


def _conversation_payload(conversation: ConversationRecord) -> ConversationResponse:
    return ConversationResponse(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


def _detail_payload(detail: ConversationDetail) -> ConversationDetailResponse:
    conversation = detail.conversation
    return ConversationDetailResponse(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        state=ConversationStateResponse(
            focus=detail.state.focus,
            slots=detail.state.slots,
            summary=detail.state.summary,
            result_refs=detail.state.result_refs,
            revision=detail.state.revision,
        ),
    )


def _message_payload(message: MessageRecord) -> MessageResponse:
    return MessageResponse(
        id=message.id,
        role=message.role,
        content=message.content,
        citations=message.citations,
        status=message.status,
        feedback=message.feedback,
        created_at=message.created_at,
    )


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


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
    trip_id = payload.trip_id if payload is not None else None
    try:
        plan = None
        canvas = None
        if trip_id is not None:
            try:
                with database.session() as session:
                    plan = trips_service.get_trip(session, trip_id)
            except TripNotFound as error:
                raise HTTPException(
                    status_code=404, detail="行程计划不存在或已被删除"
                ) from error
            except TripValidationError as error:
                raise HTTPException(status_code=422, detail="行程计划数据无效") from error
            # 在线经停查询在短读事务关闭后执行，不持有 SQLite 事务。
            canvas = trip_canvas(plan, railway_of(request))
            if title is None:
                title = plan.title
        with database.session() as session:
            conversation = conversation_service.create_conversation(session, title=title)
            if plan is not None and canvas is not None:
                update_conversation_state(
                    session,
                    conversation.id,
                    focus={
                        "active_plan": {
                            "trip_id": str(plan.id),
                            "revision": plan.revision,
                        },
                        "last_canvas": canvas.model_dump(mode="json"),
                        RESUME_BASELINE_KEY: resume_baseline_payload(plan),
                    },
                    result_refs=[
                        {
                            "kind": "trip",
                            "id": str(plan.id),
                            "revision": plan.revision,
                        }
                    ],
                    bump_revision=False,
                )
            return _conversation_payload(conversation)
    except ConversationValidationError as error:
        raise conversation_http_error(error) from error


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailResponse,
    summary="读取会话详情与只读状态",
)
def get_conversation(request: Request, conversation_id: uuid.UUID) -> ConversationDetailResponse:
    database = _database(request)
    try:
        with database.session() as session:
            detail = conversation_service.get_conversation_detail(session, conversation_id)
            return _detail_payload(detail)
    except ConversationNotFound as error:
        raise conversation_http_error(error) from error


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
        raise conversation_http_error(error) from error


@router.delete("/conversations/{conversation_id}", status_code=204, summary="删除会话")
def delete_conversation(request: Request, conversation_id: uuid.UUID) -> Response:
    database = _database(request)
    try:
        with database.session() as session:
            conversation_service.delete_conversation(session, conversation_id)
    except ConversationNotFound as error:
        raise conversation_http_error(error) from error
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
        raise conversation_http_error(error) from error


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=202,
    response_model=MessageSubmitResponse,
    summary="提交用户消息并创建执行记录",
)
async def submit_message(
    request: Request, conversation_id: uuid.UUID, payload: MessageCreateRequest
) -> MessageSubmitResponse:
    database = _database(request)
    try:
        submission = conversation_service.submit_message_with_retry(
            database,
            conversation_id,
            client_message_id=payload.client_message_id,
            content=payload.content,
            source=payload.source,
            canvas=payload.canvas,
            write_guard=payload.write_guard,
        )
    except (
        ConversationNotFound,
        ClientMessageConflict,
        ConversationValidationError,
    ) as error:
        raise conversation_http_error(error) from error
    response = MessageSubmitResponse(
        message_id=submission.message.id,
        run_id=submission.run.id,
        status=submission.run.status,
    )
    request.app.state.run_manager.start(submission.run.id)
    return response


class FeedbackUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Literal["UP", "DOWN"] | None


@router.patch(
    "/conversations/{conversation_id}/messages/{message_id}/feedback",
    response_model=MessageResponse,
    summary="保存或清除指定助手回复版本的反馈",
)
def update_message_feedback(
    request: Request,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: FeedbackUpdateRequest,
) -> MessageResponse:
    database = _database(request)
    try:
        with database.session() as session:
            message = conversation_service.update_message_feedback(
                session,
                conversation_id,
                message_id,
                value=payload.value,
            )
            return _message_payload(message)
    except (
        ConversationNotFound,
        MessageNotFound,
        ConversationValidationError,
    ) as error:
        raise conversation_http_error(error) from error
