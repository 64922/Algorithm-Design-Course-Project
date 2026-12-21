"""行程管理 REST：GET /api/trips、POST /api/trips/{id}/copy、DELETE /api/trips/{id}。"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import select

from app.api.trip_support import (
    TripGetResponse,
    clear_conversation_binding,
    clock_of,
    database_of,
    json_error,
    matching_states,
    railway_of,
    sync_conversation_binding,
    trip_canvas,
)
from app.conversation.models import ConversationState
from app.conversation.trip_binding import baseline_plan_for, clear_resume_baseline
from app.core.time import SHANGHAI_TZ
from app.planning.adoption import draft_for_plan
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.plan_mapping import TripSummaryRecord
from app.trips.schemas import TripPlan

router = APIRouter(tags=["trips"])


class TripListResponse(BaseModel):
    today: date
    items: list[TripSummaryRecord]


class CopyTripRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int
    title: str | None = None
    conversation_id: uuid.UUID | None = None
    restore_original: bool = False

    @field_validator("restore_original", mode="before")
    @classmethod
    def _strict_restore(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise ValueError("restore_original 必须是布尔值")
        return value

    @field_validator("expected_revision", mode="before")
    @classmethod
    def _strict_revision(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("expected_revision 必须是正整数")
        return value

    @field_validator("title")
    @classmethod
    def _title_type(cls, value: str | None) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("标题必须是文本")
        return value


@router.get("/trips", response_model=TripListResponse, summary="列出或按标题/城市搜索计划")
def list_trips(
    request: Request, q: str | None = Query(default=None, max_length=200)
) -> TripListResponse:
    database = database_of(request)
    now = clock_of(request)()
    today = now.astimezone(SHANGHAI_TZ).date()
    try:
        with database.session() as session:
            items = trips_service.list_trip_summaries(session, query=q)
    except TripValidationError as error:
        raise HTTPException(status_code=422, detail="行程计划数据无效") from error
    return TripListResponse(today=today, items=items)


@router.post(
    "/trips/{trip_id}/copy",
    status_code=201,
    response_model=TripGetResponse,
    summary="复制为独立计划（不复制订单）",
)
def copy_trip(
    request: Request, trip_id: uuid.UUID, payload: CopyTripRequest
) -> Any:
    database = database_of(request)
    railway = railway_of(request)
    now = clock_of(request)()
    if payload.restore_original and payload.conversation_id is None:
        return json_error(
            request,
            422,
            "VALIDATION_ERROR",
            "另存为新计划并恢复原计划时必须指定当前会话",
            retryable=False,
        )
    try:
        with database.session() as session:
            restore_plan: TripPlan | None = None
            row = None
            if payload.conversation_id is not None:
                row = session.scalar(
                    select(ConversationState).where(
                        ConversationState.conversation_id == payload.conversation_id
                    )
                )
                if row is None:
                    raise HTTPException(status_code=404, detail="会话不存在或已被删除")
            if payload.restore_original and row is not None:
                restore_plan = baseline_plan_for(dict(row.focus or {}), trip_id)
                if restore_plan is None:
                    raise HTTPException(
                        status_code=422, detail="当前会话缺少可恢复的原计划快照"
                    )
            plan = trips_service.copy_trip(
                session,
                trip_id,
                expected_revision=payload.expected_revision,
                title=payload.title,
                now=now,
            )
            if restore_plan is not None:
                # 另存副本后把原计划内容/状态恢复为续编前（或最近一次“更新原计划”）快照。
                trips_service.save_trip(
                    session,
                    trip_id,
                    draft_for_plan(restore_plan),
                    expected_revision=payload.expected_revision,
                    now=now,
                )
        # 在线经停网络查询必须在写事务提交关闭后执行。
        canvas = trip_canvas(plan, railway)
        if payload.conversation_id is not None:
            with database.session() as session:
                row = session.scalar(
                    select(ConversationState).where(
                        ConversationState.conversation_id == payload.conversation_id
                    )
                )
                if row is not None:
                    clear_resume_baseline(session, row)
                    sync_conversation_binding(session, [row], plan.id, canvas)
    except HTTPException:
        raise
    except TripNotFound as error:
        raise HTTPException(status_code=404, detail="行程计划不存在或已被删除") from error
    except TripRevisionConflict as error:
        latest = error.current_revision
        return json_error(
            request,
            409,
            "REVISION_CONFLICT",
            f"行程计划版本冲突：期望版本 {error.expected_revision}，当前最新 revision 为 {latest}",
            retryable=True,
            extra={"latest_trip_id": str(trip_id), "latest_revision": latest},
        )
    except TripValidationError as error:
        return json_error(
            request, 422, "VALIDATION_ERROR", str(error), retryable=False
        )
    return TripGetResponse(plan=plan, revision=plan.revision, canvas=canvas)


@router.delete("/trips/{trip_id}", status_code=204, summary="删除计划（不删除乘车人与订单）")
def delete_trip(
    request: Request,
    trip_id: uuid.UUID,
    expected_revision: int = Query(..., ge=1),
) -> Response:
    database = database_of(request)
    try:
        with database.session() as session:
            rows = matching_states(session, trip_id, None)
            trips_service.delete_trip(
                session, trip_id, expected_revision=expected_revision
            )
            clear_conversation_binding(session, rows, trip_id)
    except TripNotFound as error:
        raise HTTPException(status_code=404, detail="行程计划不存在或已被删除") from error
    except TripRevisionConflict as error:
        latest = error.current_revision
        return json_error(
            request,
            409,
            "REVISION_CONFLICT",
            f"行程计划版本冲突：期望版本 {error.expected_revision}，当前最新 revision 为 {latest}",
            retryable=True,
            extra={"latest_trip_id": str(trip_id), "latest_revision": latest},
        )
    return Response(status_code=204)


__all__ = ["CopyTripRequest", "router"]
