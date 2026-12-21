"""行程计划 REST：GET/PATCH /api/trips/{id}，保存/重命名与修改共用事务用例。"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator
from sqlalchemy import select

from app.agent.railway_source_stage import resolve_effective_source
from app.api.trip_support import (
    TripGetResponse,
    clock_of,
    database_of,
    json_error,
    matching_states,
    railway_of,
    stops_lookup,
    sync_conversation_binding,
    trip_canvas,
)
from app.conversation.models import ConversationState
from app.conversation.trip_binding import refresh_resume_baseline
from app.planning.canvas import CanvasData
from app.planning.modification import (
    PlanConflictError,
    modify_trip_with_database,
)
from app.planning.modification_schemas import KNOWN_CHANGE_FIELDS, PlanChanges
from app.planning.result_sets import build_result_set, result_set_collection
from app.planning.schemas import PlanningResult
from app.planning.service import PlanningService
from app.railway.enums import SeatType
from app.railway.online_errors import OnlineRailwayError
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.schemas import TripPlan

router = APIRouter(tags=["trips"])


class TripPatchResponse(BaseModel):
    plan: TripPlan
    revision: int
    changes: dict[str, object]
    affected_segments: list[int]
    planning: PlanningResult | None = None
    canvas: CanvasData | None = None


class TripPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int | None = None
    revision: int | None = None
    changes: dict[str, Any] | None = None
    status: Literal["SAVED"] | None = None
    title: str | None = None
    passenger_count: int | None = None
    passenger_ids: list[uuid.UUID] | None = None
    budget: dict[str, Any] | None = None
    seat_type: SeatType | None = None
    dates: list[date] | None = None
    departure_dates: list[date] | None = None
    segments: list[dict[str, Any]] | None = None
    stay_extension: dict[str, Any] | None = None
    stay_extensions: list[dict[str, Any]] | None = None
    selection: dict[str, Any] | None = None
    conversation_id: uuid.UUID | None = None

    @field_validator("expected_revision", "revision", mode="before")
    @classmethod
    def _strict_revision(cls, value: object) -> object:
        if value is None:
            return value
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("revision 必须是正整数")
        return value

    @model_validator(mode="after")
    def _validate_request(self) -> TripPatchRequest:
        if self.expected_revision is None and self.revision is None:
            raise ValueError("expected_revision 必填")
        if (
            self.expected_revision is not None
            and self.revision is not None
            and self.expected_revision != self.revision
        ):
            raise ValueError("expected_revision 与 revision 不一致")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status 不能为 null")
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title 不能为 null")
        flattened = [
            name for name in KNOWN_CHANGE_FIELDS if name in self.model_fields_set
        ]
        if self.status is not None:
            non_title = [name for name in flattened if name != "title"]
            if self.changes is not None or non_title:
                raise ValueError("保存状态不能与其他修改字段同时提供")
            return self
        if self.changes is not None:
            if flattened:
                raise ValueError("changes 与平铺修改字段不能同时提供")
        elif not flattened:
            raise ValueError("至少需要提供 changes 或一项修改字段")
        return self

    def expected(self) -> int:
        revision = (
            self.expected_revision
            if self.expected_revision is not None
            else self.revision
        )
        assert revision is not None
        return revision

    def plan_changes(self) -> PlanChanges:
        if "changes" in self.model_fields_set:
            if self.changes is None:
                raise ValueError("changes 必须是对象")
            return PlanChanges.model_validate(self.changes)
        flattened: dict[str, object] = {
            name: getattr(self, name)
            for name in KNOWN_CHANGE_FIELDS
            if name in self.model_fields_set
        }
        return PlanChanges.model_validate(flattened)


@router.get(
    "/trips/{trip_id}",
    response_model=TripGetResponse,
    summary="读取计划详情与当前画布",
)
def get_trip(request: Request, trip_id: uuid.UUID) -> TripGetResponse:
    database = database_of(request)
    railway = railway_of(request)
    try:
        with database.session() as session:
            plan = trips_service.get_trip(session, trip_id)
    except TripNotFound as error:
        raise HTTPException(status_code=404, detail="行程计划不存在或已被删除") from error
    except TripValidationError as error:
        raise HTTPException(status_code=422, detail="行程计划数据无效") from error
    canvas = trip_canvas(plan, railway)
    return TripGetResponse(plan=plan, revision=plan.revision, canvas=canvas)


@router.patch(
    "/trips/{trip_id}",
    summary="提交画布修改、保存计划或重命名（期望版本必填）",
)
def patch_trip(request: Request, trip_id: uuid.UUID, payload: TripPatchRequest) -> Any:
    database = database_of(request)
    is_save = payload.status is not None
    changes: PlanChanges | None = None
    is_title_only = False
    if not is_save:
        try:
            changes = payload.plan_changes()
        except (ValidationError, ValueError):
            return json_error(
                request,
                422,
                "VALIDATION_ERROR",
                "变更内容不合法，请检查字段后重试",
                retryable=False,
            )
        is_title_only = changes.model_fields_set == {"title"} and changes.title is not None
    expected_revision = payload.expected()
    railway = railway_of(request)
    planning = PlanningService(database, railway=railway, clock=clock_of(request))
    online_errors: list[OnlineRailwayError] = []
    try:
        now_value = clock_of(request)()
        if is_save:
            title_arg = (
                payload.title if "title" in payload.model_fields_set else None
            )
            with database.session() as session:
                plan = trips_service.mark_trip_saved(
                    session,
                    trip_id,
                    expected_revision=expected_revision,
                    title=title_arg,
                    now=now_value,
                )
            # 在线经停查询在写事务提交关闭后执行。
            canvas = trip_canvas(plan, railway)
            with database.session() as session:
                matched_rows = matching_states(session, trip_id, payload.conversation_id)
                if matched_rows:
                    sync_conversation_binding(session, matched_rows, trip_id, canvas)
                    refresh_resume_baseline(session, matched_rows, plan)
            result_changes: dict[str, object] = {"status": "SAVED"}
            if title_arg is not None:
                result_changes["title"] = plan.title
            return TripPatchResponse(
                plan=plan,
                revision=plan.revision,
                changes=result_changes,
                affected_segments=[],
                planning=None,
                canvas=canvas,
            )
        if is_title_only:
            assert changes is not None and changes.title is not None
            with database.session() as session:
                plan = trips_service.rename_trip(
                    session,
                    trip_id,
                    expected_revision=expected_revision,
                    title=changes.title,
                    now=now_value,
                )
            canvas = trip_canvas(plan, railway)
            with database.session() as session:
                matched_rows = matching_states(session, trip_id, payload.conversation_id)
                if matched_rows:
                    sync_conversation_binding(session, matched_rows, trip_id, canvas)
            return TripPatchResponse(
                plan=plan,
                revision=plan.revision,
                changes={"title": plan.title},
                affected_segments=[],
                planning=None,
                canvas=canvas,
            )
        assert changes is not None
        with database.session() as session:
            if payload.conversation_id is not None:
                explicit = session.scalar(
                    select(ConversationState).where(
                        ConversationState.conversation_id == payload.conversation_id
                    )
                )
                focus_context: dict[str, Any] = (
                    dict(explicit.focus or {}) if explicit is not None else {}
                )
            else:
                bound_rows = matching_states(session, trip_id, None)
                focus_context = (
                    dict(bound_rows[0].focus or {}) if bound_rows else {}
                )
        source = resolve_effective_source(
            focus_context, online_configured=railway.online_configured
        )
        planning_sets = result_set_collection(
            focus_context.get("planning_result_sets")
        )
        result = modify_trip_with_database(
            database,
            trip_id=trip_id,
            expected_revision=expected_revision,
            changes=changes,
            planning_service=planning,
            stops_lookup=stops_lookup(railway, source),
            source=source,
            on_online_error=online_errors.append,
            planning_sets=planning_sets,
            now=now_value,
        )
        if result.canvas is not None:
            result_set = build_result_set(
                result.plan, result.planning_result, result.result_set_id
            )
            with database.session() as session:
                matched_rows = matching_states(session, trip_id, payload.conversation_id)
                if matched_rows:
                    sync_conversation_binding(
                        session,
                        matched_rows,
                        trip_id,
                        result.canvas,
                        result_set,
                    )
        result_plan = result.plan
        result_changes = result.changes
        result_affected = result.affected_segments
        result_planning: PlanningResult | None = result.planning_result
        result_canvas = result.canvas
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
    except PlanConflictError as error:
        if online_errors:
            online_error = online_errors[0]
            return json_error(
                request,
                503,
                online_error.code,
                online_error.message,
                retryable=online_error.retryable,
            )
        return json_error(
            request,
            409,
            "PLAN_CONFLICT",
            error.message,
            retryable=False,
        )
    except TripValidationError as error:
        return json_error(
            request,
            422,
            "VALIDATION_ERROR",
            str(error),
            retryable=False,
        )
    except ValidationError:
        return json_error(
            request,
            422,
            "VALIDATION_ERROR",
            "变更内容不合法，请检查字段后重试",
            retryable=False,
        )
    return TripPatchResponse(
        plan=result_plan,
        revision=result_plan.revision,
        changes=result_changes,
        affected_segments=result_affected,
        planning=result_planning,
        canvas=result_canvas,
    )


__all__ = ["TripPatchRequest", "TripPatchResponse", "router"]
