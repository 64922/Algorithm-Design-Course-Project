"""行程管理工具 handler：list_trips、save_trip、rename_trip、copy_trip、delete_trip。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent import tool_schemas
from app.agent.tool_schemas import (
    CopyTripData,
    CopyTripInput,
    CopyTripOutput,
    DeleteTripData,
    DeleteTripInput,
    DeleteTripOutput,
    ListTripsData,
    ListTripsInput,
    ListTripsOutput,
    RenameTripData,
    RenameTripInput,
    RenameTripOutput,
    SaveTripData,
    SaveTripInput,
    SaveTripOutput,
)
from app.conversation.models import ConversationState
from app.conversation.trip_binding import (
    bound_to_trip,
    clear_conversation_binding,
    conversation_refs,
    matching_states,
    sync_conversation_binding,
)
from app.core.time import to_utc, utc_now
from app.planning.canvas import CanvasData, build_canvas
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
from app.tool_contract import ToolStatus, error_result
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.schemas import TripPlan

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler
    from app.railway.service import RailwayQueryService


def build_trip_management_handlers(
    database: Any,
    railway: RailwayQueryService,
    clock: Callable[[], Any],
) -> dict[str, ToolHandler]:
    def now_value() -> datetime:
        value = clock()
        return to_utc(value) if isinstance(value, datetime) else utc_now()

    def cancelled(context: AgentContext) -> bool:
        event = context.cancel_event
        if event is not None and event.is_set():
            return True
        return bool(context.cancel_check is not None and context.cancel_check())

    def cancelled_output(output_model: type[BaseModel]) -> BaseModel:
        return error_result(
            output_model,
            ToolStatus.FAILED,
            "TOOL_CANCELLED",
            "执行已停止，未写入计划",
            False,
        )

    def invalid_output(
        output_model: type[BaseModel], message: str = "参数不合法，请检查字段后重试"
    ) -> BaseModel:
        return error_result(output_model, ToolStatus.FAILED, "INVALID_PARAMS", message, False)

    def not_found_output(output_model: type[BaseModel]) -> BaseModel:
        return output_model.model_validate(
            {
                "status": ToolStatus.NO_RESULT,
                "data": None,
                "error": None,
                "missing_fields": [],
                "degraded": False,
            }
        )

    def conflict_output(
        output_model: type[BaseModel], expected: int, latest: int
    ) -> BaseModel:
        return error_result(
            output_model,
            ToolStatus.CONFLICT,
            "REVISION_CONFLICT",
            f"行程计划版本冲突：期望版本 {expected}，当前最新 revision 为 {latest}",
            True,
        )

    def unavailable_output(output_model: type[BaseModel]) -> BaseModel:
        return error_result(
            output_model,
            ToolStatus.UNAVAILABLE,
            "DATA_SOURCE_UNAVAILABLE",
            "本地行程数据暂不可用，请稍后重试",
            True,
        )

    def latest_revision(trip_id: uuid.UUID, fallback: int) -> int | None:
        try:
            with database.session() as session:
                return trips_service.get_trip(session, trip_id).revision
        except TripNotFound:
            return None
        except (TripValidationError, SQLAlchemyError):
            return fallback

    def authorize(
        context: AgentContext,
        trip_id: uuid.UUID,
        revision: int,
        output_model: type[BaseModel],
    ) -> BaseModel | None:
        if trip_id not in context.allowed_trip_ids:
            return error_result(
                output_model,
                ToolStatus.CONFLICT,
                "UNAUTHORIZED_OBJECT",
                "目标计划不属于当前会话或执行上下文",
                False,
            )
        if context.trip_revisions.get(trip_id) != revision:
            latest = latest_revision(trip_id, revision)
            if latest is None:
                return not_found_output(output_model)
            return conflict_output(output_model, revision, latest)
        return None

    def canvas_for(plan: TripPlan) -> CanvasData:
        sources = {
            leg.source for segment in plan.segments for leg in segment.legs
        }
        if DataSource.ONLINE_JISU in sources:
            source = DataSource.ONLINE_JISU
        elif sources:
            source = next(iter(sources))
        else:
            source = SOURCE_LOCAL_SIMULATED
        candidate_ids = [
            leg.service_snapshot.candidate_id
            for segment in plan.segments
            for leg in segment.legs
        ]
        stops = railway.stops_for(candidate_ids, source=source)
        return build_canvas(
            plan,
            planning=None,
            result_set_id=None,
            stops_lookup=lambda candidate_id: stops.get(candidate_id),
        )

    def sync_current_conversation(
        session: Any, context: AgentContext, plan: TripPlan, canvas: CanvasData
    ) -> None:
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == context.conversation_id
            )
        )
        if row is None:
            return
        focus = dict(row.focus or {})
        if not bound_to_trip(focus, conversation_refs(row), str(plan.id)):
            return
        sync_conversation_binding(session, [row], plan.id, canvas)

    def list_trips_handler(payload: Any, _context: AgentContext) -> BaseModel:
        try:
            request = ListTripsInput.model_validate(payload)
        except ValidationError:
            return invalid_output(ListTripsOutput)
        try:
            with database.session() as session:
                summaries = trips_service.list_trip_summaries(session, query=request.query)
        except TripValidationError:
            return error_result(
                ListTripsOutput,
                ToolStatus.FAILED,
                "TRIP_INVALID",
                "行程计划数据无效，无法读取",
                False,
            )
        except SQLAlchemyError:
            return unavailable_output(ListTripsOutput)
        items = [
            tool_schemas.TripSummary(
                id=summary.id,
                title=summary.title,
                status=summary.status.value,
                revision=summary.revision,
                updated_at=summary.updated_at,
            )
            for summary in summaries
        ]
        return ListTripsOutput(
            status=ToolStatus.SUCCESS if items else ToolStatus.NO_RESULT,
            data=ListTripsData(items=items),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def save_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        try:
            request = SaveTripInput.model_validate(payload)
        except ValidationError:
            return invalid_output(SaveTripOutput)
        denied = authorize(context, request.trip_id, request.revision, SaveTripOutput)
        if denied is not None:
            return denied
        if cancelled(context):
            return cancelled_output(SaveTripOutput)
        try:
            with database.session() as session:
                plan = trips_service.mark_trip_saved(
                    session,
                    request.trip_id,
                    expected_revision=request.revision,
                    title=request.title,
                    now=now_value(),
                )
                canvas = canvas_for(plan)
                sync_current_conversation(session, context, plan, canvas)
        except TripRevisionConflict as error:
            return conflict_output(SaveTripOutput, request.revision, error.current_revision)
        except TripNotFound:
            return not_found_output(SaveTripOutput)
        except TripValidationError as error:
            return invalid_output(SaveTripOutput, str(error) or "保存计划参数不合法")
        except SQLAlchemyError:
            return unavailable_output(SaveTripOutput)
        return SaveTripOutput(
            status=ToolStatus.SUCCESS,
            data=SaveTripData(trip_id=plan.id, revision=plan.revision),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def rename_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        try:
            request = RenameTripInput.model_validate(payload)
        except ValidationError:
            return invalid_output(RenameTripOutput, "标题不能为空且不能超过 200 个字符")
        denied = authorize(context, request.trip_id, request.revision, RenameTripOutput)
        if denied is not None:
            return denied
        if cancelled(context):
            return cancelled_output(RenameTripOutput)
        try:
            with database.session() as session:
                plan = trips_service.rename_trip(
                    session,
                    request.trip_id,
                    expected_revision=request.revision,
                    title=request.title,
                    now=now_value(),
                )
                canvas = canvas_for(plan)
                sync_current_conversation(session, context, plan, canvas)
        except TripRevisionConflict as error:
            return conflict_output(RenameTripOutput, request.revision, error.current_revision)
        except TripNotFound:
            return not_found_output(RenameTripOutput)
        except TripValidationError as error:
            return invalid_output(RenameTripOutput, str(error) or "标题不合法")
        except SQLAlchemyError:
            return unavailable_output(RenameTripOutput)
        return RenameTripOutput(
            status=ToolStatus.SUCCESS,
            data=RenameTripData(
                trip_id=plan.id, title=plan.title, revision=plan.revision
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def copy_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        try:
            request = CopyTripInput.model_validate(payload)
        except ValidationError:
            return invalid_output(CopyTripOutput)
        denied = authorize(context, request.trip_id, request.revision, CopyTripOutput)
        if denied is not None:
            return denied
        if cancelled(context):
            return cancelled_output(CopyTripOutput)
        try:
            with database.session() as session:
                plan = trips_service.copy_trip(
                    session,
                    request.trip_id,
                    expected_revision=request.revision,
                    title=request.title,
                    now=now_value(),
                )
        except TripRevisionConflict as error:
            return conflict_output(CopyTripOutput, request.revision, error.current_revision)
        except TripNotFound:
            return not_found_output(CopyTripOutput)
        except TripValidationError as error:
            return invalid_output(CopyTripOutput, str(error) or "复制计划参数不合法")
        except SQLAlchemyError:
            return unavailable_output(CopyTripOutput)
        return CopyTripOutput(
            status=ToolStatus.SUCCESS,
            data=CopyTripData(trip_id=plan.id, revision=plan.revision),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def delete_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        try:
            request = DeleteTripInput.model_validate(payload)
        except ValidationError:
            return invalid_output(DeleteTripOutput)
        denied = authorize(context, request.trip_id, request.revision, DeleteTripOutput)
        if denied is not None:
            return denied
        if cancelled(context):
            return cancelled_output(DeleteTripOutput)
        try:
            with database.session() as session:
                rows = matching_states(session, request.trip_id, None)
                trips_service.delete_trip(
                    session, request.trip_id, expected_revision=request.revision
                )
                clear_conversation_binding(session, rows, request.trip_id)
        except TripRevisionConflict as error:
            return conflict_output(DeleteTripOutput, request.revision, error.current_revision)
        except TripNotFound:
            return not_found_output(DeleteTripOutput)
        except TripValidationError as error:
            return invalid_output(DeleteTripOutput, str(error) or "删除计划参数不合法")
        except SQLAlchemyError:
            return unavailable_output(DeleteTripOutput)
        return DeleteTripOutput(
            status=ToolStatus.SUCCESS,
            data=DeleteTripData(trip_id=request.trip_id),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    return {
        "list_trips": list_trips_handler,
        "save_trip": save_trip_handler,
        "rename_trip": rename_trip_handler,
        "copy_trip": copy_trip_handler,
        "delete_trip": delete_trip_handler,
    }


__all__ = ["build_trip_management_handlers"]
