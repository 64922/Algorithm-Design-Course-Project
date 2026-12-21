"""行程计划 REST：GET/PATCH /api/trips/{id}，与工具 modify_trip 共用修改用例。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator
from sqlalchemy import select

from app.agent.railway_source_stage import resolve_effective_source
from app.api.errors import error_body, request_id_for
from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.core.time import utc_now
from app.database.session import Database
from app.planning.canvas import CanvasData, StopsLookup, build_canvas
from app.planning.modification import PlanConflictError, modify_trip
from app.planning.modification_schemas import KNOWN_CHANGE_FIELDS, PlanChanges
from app.planning.result_sets import (
    PlanningResultSet,
    build_result_set,
    merge_result_sets,
    result_set_collection,
)
from app.planning.schemas import PlanningResult
from app.planning.service import PlanningService
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource, SeatType
from app.railway.online_errors import OnlineRailwayError
from app.railway.schemas import TrainStop
from app.railway.service import RailwayQueryService
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.schemas import TripPlan

router = APIRouter(tags=["trips"])


class TripGetResponse(BaseModel):
    plan: TripPlan
    revision: int
    canvas: CanvasData | None = None


class TripPatchResponse(BaseModel):
    plan: TripPlan
    revision: int
    changes: dict[str, object]
    affected_segments: list[int]
    planning: PlanningResult
    canvas: CanvasData | None = None


class TripPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int | None = None
    revision: int | None = None
    changes: dict[str, Any] | None = None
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
        flattened = [
            name
            for name in KNOWN_CHANGE_FIELDS
            if name in self.model_fields_set
        ]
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


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _railway(request: Request) -> RailwayQueryService:
    """复用应用装配的工具注册表在线客户端/设置，保证 REST 与对话来源一致。"""

    database = _database(request)
    registry = getattr(request.app.state, "tool_registry", None)
    railway = getattr(registry, "railway", None)
    if isinstance(railway, RailwayQueryService):
        return railway
    settings = cast(Settings, request.app.state.settings)
    return RailwayQueryService(database, settings=settings)


def _clock(request: Request) -> Any:
    registry = getattr(request.app.state, "tool_registry", None)
    clock = getattr(registry, "clock", None)
    return clock if callable(clock) else utc_now


def _json_error(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool,
    extra: dict[str, object] | None = None,
) -> JSONResponse:
    body = error_body(code, message, retryable, request_id_for(request))
    if extra:
        error = cast(dict[str, object], body["error"])
        error.update(extra)
    return JSONResponse(status_code=status_code, content=body)


def _stops_lookup(
    railway: RailwayQueryService, source: DataSource
) -> StopsLookup:
    def lookup(candidate_id: uuid.UUID) -> list[TrainStop] | None:
        return railway.stops_for([candidate_id], source=source).get(candidate_id)

    return lookup


def _plan_source(plan: TripPlan) -> DataSource:
    sources = {
        leg.source
        for segment in plan.segments
        for leg in segment.legs
    }
    if DataSource.ONLINE_JISU in sources:
        return DataSource.ONLINE_JISU
    if sources:
        return next(iter(sources))
    return SOURCE_LOCAL_SIMULATED


def _bound_to_trip(
    focus: dict[str, Any], result_refs: list[dict[str, Any]], trip_id: str
) -> bool:
    active = focus.get("active_plan")
    if isinstance(active, dict) and active.get("trip_id") == trip_id:
        return True
    for ref in reversed(result_refs):
        if str(ref.get("kind", "")).strip().lower() not in {"trip", "plan"}:
            continue
        return ref.get("id") == trip_id
    return False


def _conversation_refs(row: ConversationState) -> list[dict[str, Any]]:
    return [
        dict(item)
        for item in (row.result_refs or [])
        if isinstance(item, dict)
    ]


def _matching_states(
    session: Any, trip_id: uuid.UUID, conversation_id: uuid.UUID | None
) -> list[ConversationState]:
    """仅返回确实引用该 trip 的会话；显式 conversation_id 时只检查该会话。"""

    trip_text = str(trip_id)
    if conversation_id is not None:
        rows = list(
            session.scalars(
                select(ConversationState).where(
                    ConversationState.conversation_id == conversation_id
                )
            )
        )
    else:
        rows = list(session.scalars(select(ConversationState)))
    return [
        row
        for row in rows
        if _bound_to_trip(
            dict(row.focus or {}), _conversation_refs(row), trip_text
        )
    ]


def _sync_conversation_binding(
    session: Any,
    rows: list[ConversationState],
    trip_id: uuid.UUID,
    canvas: CanvasData,
    result_set: PlanningResultSet | None = None,
) -> None:
    """PATCH 画布编辑后只同步已匹配的会话，不改历史消息与分支树。"""

    trip_text = str(trip_id)
    for row in rows:
        focus = dict(row.focus or {})
        refs = _conversation_refs(row)
        focus["last_canvas"] = canvas.model_dump(mode="json")
        focus["active_plan"] = {"trip_id": trip_text, "revision": canvas.revision}
        if result_set is not None:
            focus["planning_result_sets"] = merge_result_sets(
                focus.get("planning_result_sets"), [result_set]
            )
        refs.append(
            {"kind": "trip", "id": trip_text, "revision": canvas.revision}
        )
        update_conversation_state(
            session,
            row.conversation_id,
            focus=focus,
            result_refs=refs,
            bump_revision=False,
        )


@router.get(
    "/trips/{trip_id}",
    response_model=TripGetResponse,
    summary="读取计划详情与当前画布",
)
def get_trip(request: Request, trip_id: uuid.UUID) -> TripGetResponse:
    database = _database(request)
    railway = _railway(request)
    try:
        with database.session() as session:
            plan = trips_service.get_trip(session, trip_id)
    except TripNotFound as error:
        raise HTTPException(status_code=404, detail="行程计划不存在或已被删除") from error
    except TripValidationError as error:
        raise HTTPException(status_code=422, detail="行程计划数据无效") from error
    source = _plan_source(plan)
    canvas = build_canvas(
        plan,
        planning=None,
        result_set_id=None,
        stops_lookup=_stops_lookup(railway, source),
    )
    return TripGetResponse(plan=plan, revision=plan.revision, canvas=canvas)


@router.patch(
    "/trips/{trip_id}",
    summary="提交画布修改（期望版本 + changes）",
)
def patch_trip(request: Request, trip_id: uuid.UUID, payload: TripPatchRequest) -> Any:
    database = _database(request)
    try:
        changes = payload.plan_changes()
    except (ValidationError, ValueError):
        return _json_error(
            request,
            422,
            "VALIDATION_ERROR",
            "变更内容不合法，请检查字段后重试",
            retryable=False,
        )
    expected_revision = payload.expected()
    railway = _railway(request)
    planning = PlanningService(database, railway=railway, clock=_clock(request))
    online_errors: list[OnlineRailwayError] = []
    try:
        with database.session() as session:
            matched_rows = _matching_states(
                session, trip_id, payload.conversation_id
            )
            focus_context: dict[str, Any] = {}
            if payload.conversation_id is not None:
                explicit = session.scalar(
                    select(ConversationState).where(
                        ConversationState.conversation_id == payload.conversation_id
                    )
                )
                if explicit is not None:
                    focus_context = dict(explicit.focus or {})
            elif matched_rows:
                focus_context = dict(matched_rows[0].focus or {})
            source = resolve_effective_source(
                focus_context, online_configured=railway.online_configured
            )
            planning_sets = result_set_collection(
                focus_context.get("planning_result_sets")
            )
            now_value = _clock(request)()
            if not isinstance(now_value, datetime):
                now_value = utc_now()
            result = modify_trip(
                session,
                trip_id=trip_id,
                expected_revision=expected_revision,
                changes=changes,
                planning_service=planning,
                stops_lookup=_stops_lookup(railway, source),
                source=source,
                on_online_error=online_errors.append,
                planning_sets=planning_sets,
                now=now_value,
            )
            if result.canvas is not None:
                result_set = build_result_set(
                    result.plan, result.planning_result, result.result_set_id
                )
                _sync_conversation_binding(
                    session, matched_rows, trip_id, result.canvas, result_set
                )
    except TripNotFound as error:
        raise HTTPException(status_code=404, detail="行程计划不存在或已被删除") from error
    except TripRevisionConflict as error:
        latest = error.current_revision
        return _json_error(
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
            return _json_error(
                request,
                503,
                online_error.code,
                online_error.message,
                retryable=online_error.retryable,
            )
        return _json_error(
            request,
            409,
            "PLAN_CONFLICT",
            error.message,
            retryable=False,
        )
    except TripValidationError as error:
        return _json_error(
            request,
            422,
            "VALIDATION_ERROR",
            str(error),
            retryable=False,
        )
    except ValidationError:
        return _json_error(
            request,
            422,
            "VALIDATION_ERROR",
            "变更内容不合法，请检查字段后重试",
            retryable=False,
        )
    return TripPatchResponse(
        plan=result.plan,
        revision=result.plan.revision,
        changes=result.changes,
        affected_segments=result.affected_segments,
        planning=result.planning_result,
        canvas=result.canvas,
    )


__all__ = ["TripPatchRequest", "router"]
