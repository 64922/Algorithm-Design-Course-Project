from __future__ import annotations

import uuid
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.conversation import branch_service
from app.conversation import service as conversation_service
from app.conversation.branching import validate_canvas_snapshot
from app.conversation.errors import (
    BranchConflict,
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
    MessageNotFound,
)
from app.database.session import Database

router = APIRouter(tags=["branching"])


class BranchTurnResponse(BaseModel):
    turn_id: uuid.UUID
    version_id: uuid.UUID
    version_position: int
    version_count: int
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID | None
    run_id: uuid.UUID | None
    question: str
    answer: str
    assistant_status: str | None
    run_status: str | None
    error_code: str | None
    citations: list[object]
    feedback: str | None
    canvas: dict[str, Any] | None


class BranchViewResponse(BaseModel):
    items: list[BranchTurnResponse]


class BranchSelectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: uuid.UUID
    version_position: int = Field(ge=0)
    canvas: dict[str, Any] | None = None

    @field_validator("canvas")
    @classmethod
    def _validate_canvas(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        try:
            return validate_canvas_snapshot(value)
        except ValueError as error:
            raise ValueError(str(error)) from error


class VersionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: str
    action: Literal["EDIT", "REGENERATE", "RETRY"]
    content: str | None = None
    source: Literal["text", "voice"]
    canvas: dict[str, Any] | None = None

    @field_validator("client_message_id")
    @classmethod
    def _validate_client_message_id(cls, value: str) -> str:
        return conversation_service.validate_client_message_id(value)

    @field_validator("canvas")
    @classmethod
    def _validate_canvas(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        try:
            return validate_canvas_snapshot(value)
        except ValueError as error:
            raise ValueError(str(error)) from error

    @model_validator(mode="after")
    def _validate_content(self) -> VersionCreateRequest:
        if self.action == "EDIT":
            if self.content is None:
                raise ValueError("编辑消息必须提供新内容")
            self.content = conversation_service.validate_message_content(self.content)
        elif self.content is not None:
            raise ValueError("仅编辑动作可以提供新内容")
        return self


class VersionSubmitResponse(BaseModel):
    message_id: uuid.UUID
    run_id: uuid.UUID
    status: str
    turn_id: uuid.UUID
    version_position: int
    version_count: int


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _map_error(error: Exception) -> HTTPException:
    if isinstance(error, (ConversationNotFound, MessageNotFound)):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, (BranchConflict, ClientMessageConflict)):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, ConversationValidationError):
        return HTTPException(status_code=422, detail=str(error))
    return HTTPException(status_code=500, detail="服务内部错误，请稍后重试")


def _view_payload(items: list[branch_service.BranchTurnView]) -> BranchViewResponse:
    return BranchViewResponse(
        items=[
            BranchTurnResponse(
                turn_id=item.turn_id,
                version_id=item.version_id,
                version_position=item.version_position,
                version_count=item.version_count,
                user_message_id=item.user_message_id,
                assistant_message_id=item.assistant_message_id,
                run_id=item.run_id,
                question=item.question,
                answer=item.answer,
                assistant_status=item.assistant_status,
                run_status=item.run_status,
                error_code=item.error_code,
                citations=item.citations,
                feedback=item.feedback,
                canvas=item.canvas,
            )
            for item in items
        ]
    )


@router.get(
    "/conversations/{conversation_id}/branches",
    response_model=BranchViewResponse,
    summary="读取当前分支视图与版本元数据",
)
def get_conversation_branches(
    request: Request, conversation_id: uuid.UUID
) -> BranchViewResponse:
    database = _database(request)
    try:
        with database.session() as session:
            items = branch_service.get_branch_view(session, conversation_id)
            return _view_payload(items)
    except (ConversationNotFound, ConversationValidationError) as error:
        raise _map_error(error) from error


@router.post(
    "/conversations/{conversation_id}/branches/select",
    response_model=BranchViewResponse,
    summary="切换回答版本并恢复视图",
)
def select_conversation_branch(
    request: Request, conversation_id: uuid.UUID, payload: BranchSelectRequest
) -> BranchViewResponse:
    database = _database(request)
    try:
        with database.session() as session:
            items = branch_service.select_branch_version(
                session,
                conversation_id,
                turn_id=payload.turn_id,
                version_position=payload.version_position,
                canvas=payload.canvas,
            )
            return _view_payload(items)
    except (ConversationNotFound, BranchConflict, ConversationValidationError) as error:
        raise _map_error(error) from error


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/versions",
    status_code=202,
    response_model=VersionSubmitResponse,
    summary="编辑、重新生成或重试当前分支回答版本",
)
async def submit_message_version(
    request: Request,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: VersionCreateRequest,
) -> VersionSubmitResponse:
    database = _database(request)
    try:
        submission = branch_service.submit_version_with_retry(
            database,
            conversation_id,
            message_id,
            client_message_id=payload.client_message_id,
            action=payload.action,
            content=payload.content,
            source=payload.source,
            canvas=payload.canvas,
        )
    except (
        ConversationNotFound,
        MessageNotFound,
        BranchConflict,
        ClientMessageConflict,
        ConversationValidationError,
    ) as error:
        raise _map_error(error) from error
    response = VersionSubmitResponse(
        message_id=submission.message.id,
        run_id=submission.run.id,
        status=submission.run.status,
        turn_id=submission.turn_id,
        version_position=submission.version_position,
        version_count=submission.version_count,
    )
    request.app.state.run_manager.start(submission.run.id)
    return response


__all__ = ["router"]
