"""行程规划与管理工具 handler：plan_trip、modify_trip 与 get_trip。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent import tool_schemas
from app.agent.railway_source_stage import context_source, plan_online_error_callback
from app.agent.tool_schemas import (
    ModifyTripData,
    ModifyTripInput,
    ModifyTripOutput,
    PlanTripData,
    PlanTripInput,
    PlanTripOutput,
)
from app.conversation.models import ConversationState
from app.planning.canvas import StopsLookup, build_canvas, result_set_id_for
from app.planning.modification import OperationCancelled, PlanConflictError, modify_trip
from app.planning.result_sets import build_result_set, merge_result_sets
from app.planning.search import rank_feasible
from app.railway.enums import DataSource
from app.railway.service import RailwayQueryService
from app.tool_contract import ToolStatus, error_result
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.models import Passenger
from app.trips.schemas import PassengerRecord, TripDraft, TripPlan
from app.trips.seed import seed_passengers

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler


def _select_plan_legs(plan: TripPlan, result: Any) -> TripPlan:
    feasible = list(result.feasible)
    selected = None
    if feasible:
        if result.recommendation is not None and result.recommendation.recommended:
            selected = result.recommendation.recommended[0].evaluation
        else:
            selected = rank_feasible(feasible)[0]
    if selected is None:
        return plan
    legs_by_position = {
        segment.segment_position: sorted(segment.legs, key=lambda item: item.position)
        for segment in selected.option.segments
    }
    segments = [
        segment.model_copy(
            update={"legs": legs_by_position.get(segment.position, [])}
        )
        for segment in plan.segments
    ]
    return TripPlan.model_validate(
        plan.model_copy(update={"segments": segments}).model_dump(mode="python")
    )


def build_trip_handlers(
    database: Any,
    railway: RailwayQueryService,
    planning: Any,
    clock: Callable[[], Any],
) -> dict[str, ToolHandler]:
    def stops_lookup_for(plan: TripPlan, source: DataSource) -> StopsLookup:
        candidate_ids = [
            leg.service_snapshot.candidate_id
            for segment in plan.segments
            for leg in segment.legs
        ]
        stops_map = railway.stops_for(candidate_ids, source=source)
        return lambda candidate_id: stops_map.get(candidate_id)

    def persist_new_draft(
        plan: TripPlan,
        selected_plan: TripPlan,
        context: AgentContext,
    ) -> TripPlan | None:
        if (
            context.draft_trip_id is None
            or selected_plan.id != context.draft_trip_id
            or selected_plan.revision != 1
            or context.trip_revisions.get(selected_plan.id) != 1
        ):
            return None
        with database.session() as session:
            seed_passengers(session)
            passenger_ids = [item.id for item in selected_plan.passengers]
            existing = set(
                session.scalars(
                    select(Passenger.id).where(Passenger.id.in_(passenger_ids))
                )
            )
            if any(item not in existing for item in passenger_ids):
                return None
            passenger_map = {
                row.id: row
                for row in session.scalars(
                    select(Passenger)
                    .where(Passenger.id.in_(passenger_ids))
                    .order_by(Passenger.position)
                )
            }
            ordered_passengers = [
                PassengerRecord(
                    id=passenger_map[item.id].id,
                    display_name=passenger_map[item.id].display_name,
                    position=passenger_map[item.id].position,
                )
                for item in selected_plan.passengers
            ]
            draft = TripDraft(
                title=selected_plan.title,
                trip_type=selected_plan.trip_type,
                status=selected_plan.status,
                passenger_ids=[item.id for item in ordered_passengers],
                segments=selected_plan.segments,
                hard_budget=plan.hard_budget,
                preferred_budget=selected_plan.preferred_budget,
                constraints=selected_plan.constraints,
            )
            return trips_service.create_trip(
                session, draft, trip_id=selected_plan.id, now=clock()
            )

    def _cancelled(context: AgentContext) -> bool:
        event = context.cancel_event
        if event is not None and event.is_set():
            return True
        return bool(context.cancel_check is not None and context.cancel_check())

    def _cancelled_output(output_model: type[BaseModel]) -> BaseModel:
        return error_result(
            output_model,
            ToolStatus.FAILED,
            "TOOL_CANCELLED",
            "执行已停止，未写入计划",
            False,
        )

    def plan_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        request = PlanTripInput.model_validate(payload)
        plan = request.plan
        source = context_source(context)
        selection_plan = plan.model_copy(update={"hard_budget": None})
        result = planning.plan_trip(
            selection_plan,
            source=source,
            cancel_check=lambda: _cancelled(context),
            on_online_error=plan_online_error_callback(context),
        )
        if _cancelled(context):
            return _cancelled_output(PlanTripOutput)
        result_set_id = result_set_id_for(plan.id, plan.revision)
        selected_plan = _select_plan_legs(plan, result)
        persisted = (
            persist_new_draft(plan, selected_plan, context)
            if result.feasible
            else None
        )
        returned_plan = persisted or selected_plan
        canvas = build_canvas(
            returned_plan,
            planning=result,
            result_set_id=result_set_id,
            stops_lookup=stops_lookup_for(returned_plan, source),
            now=clock(),
        )
        return PlanTripOutput(
            status=ToolStatus.SUCCESS,
            data=PlanTripData(
                result_set_id=result_set_id,
                planning_result=result,
                plan=returned_plan,
                canvas=canvas,
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def modify_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
        request = ModifyTripInput.model_validate(payload)
        if request.trip_id not in context.allowed_trip_ids:
            return error_result(
                ModifyTripOutput,
                ToolStatus.CONFLICT,
                "UNAUTHORIZED_OBJECT",
                "目标计划不属于当前会话或执行上下文",
                False,
            )
        if context.trip_revisions.get(request.trip_id) != request.revision:
            try:
                with database.session() as session:
                    latest = trips_service.get_trip(session, request.trip_id).revision
            except TripNotFound:
                return ModifyTripOutput(
                    status=ToolStatus.NO_RESULT,
                    data=None,
                    error=None,
                    missing_fields=[],
                    degraded=False,
                )
            except (TripValidationError, SQLAlchemyError):
                latest = request.revision
            return error_result(
                ModifyTripOutput,
                ToolStatus.CONFLICT,
                "REVISION_CONFLICT",
                (
                    f"行程计划版本冲突：期望版本 {request.revision}，"
                    f"当前最新 revision 为 {latest}"
                ),
                True,
            )
        source = context_source(context)

        def stops_for_new_legs(candidate_id: Any) -> Any:
            return railway.stops_for(
                [candidate_id],
                source=source,
                cancel_check=lambda: _cancelled(context),
            ).get(candidate_id)

        try:
            with database.session() as session:
                state_row = session.scalar(
                    select(ConversationState).where(
                        ConversationState.conversation_id == context.conversation_id
                    )
                )
                combined_sets: dict[str, Any] = {}
                if state_row is not None:
                    raw_sets = (state_row.focus or {}).get("planning_result_sets")
                    if isinstance(raw_sets, dict):
                        combined_sets.update(raw_sets)
                combined_sets.update(context.planning_sets)
                result = modify_trip(
                    session,
                    trip_id=request.trip_id,
                    expected_revision=request.revision,
                    changes=request.changes,
                    planning_service=planning,
                    stops_lookup=stops_for_new_legs,
                    now=clock(),
                    source=source,
                    cancel_check=lambda: _cancelled(context),
                    on_online_error=plan_online_error_callback(context),
                    planning_sets=combined_sets,
                )
                new_set = build_result_set(
                    result.plan, result.planning_result, result.result_set_id
                )
                merged = merge_result_sets(combined_sets, [new_set])
                context.planning_sets.clear()
                context.planning_sets.update(merged)
        except OperationCancelled:
            return _cancelled_output(ModifyTripOutput)
        except TripRevisionConflict as error:
            return error_result(
                ModifyTripOutput,
                ToolStatus.CONFLICT,
                "REVISION_CONFLICT",
                (
                    f"行程计划版本冲突：期望版本 {request.revision}，"
                    f"当前最新 revision 为 {error.current_revision}"
                ),
                True,
            )
        except PlanConflictError as error:
            return error_result(
                ModifyTripOutput,
                ToolStatus.CONFLICT,
                "PLAN_CONFLICT",
                error.message,
                False,
            )
        except TripNotFound:
            return ModifyTripOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        except ValidationError:
            return error_result(
                ModifyTripOutput,
                ToolStatus.FAILED,
                "INVALID_PARAMS",
                "修改内容不合法，请检查字段后重试",
                False,
            )
        except (TripValidationError, ValueError) as error:
            return error_result(
                ModifyTripOutput,
                ToolStatus.CONFLICT,
                "PLAN_CONFLICT",
                str(error) or "修改后的计划与当前条件冲突",
                False,
            )
        except SQLAlchemyError:
            return error_result(
                ModifyTripOutput,
                ToolStatus.UNAVAILABLE,
                "DATA_SOURCE_UNAVAILABLE",
                "本地行程数据暂不可用，请稍后重试",
                True,
            )
        return ModifyTripOutput(
            status=ToolStatus.SUCCESS,
            data=ModifyTripData(
                trip_id=result.plan.id,
                revision=result.plan.revision,
                changes=result.changes,
                plan=result.plan,
                planning_result=result.planning_result,
                affected_segments=result.affected_segments,
                result_set_id=result.result_set_id,
                canvas=result.canvas,
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def get_trip_handler(payload: Any, _context: AgentContext) -> BaseModel:
        request = tool_schemas.GetTripInput.model_validate(payload)
        try:
            with database.session() as session:
                plan: TripPlan = trips_service.get_trip(session, request.trip_id)
        except TripNotFound:
            return tool_schemas.GetTripOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        except TripValidationError:
            return error_result(
                tool_schemas.GetTripOutput,
                ToolStatus.FAILED,
                "TRIP_INVALID",
                "行程计划数据无效，无法读取",
                False,
            )
        except SQLAlchemyError:
            return error_result(
                tool_schemas.GetTripOutput,
                ToolStatus.UNAVAILABLE,
                "DATA_SOURCE_UNAVAILABLE",
                "本地行程数据暂不可用，请稍后重试",
                True,
            )
        return tool_schemas.GetTripOutput(
            status=ToolStatus.SUCCESS,
            data=plan,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    return {
        "plan_trip": plan_trip_handler,
        "modify_trip": modify_trip_handler,
        "get_trip": get_trip_handler,
    }


__all__ = ["build_trip_handlers"]
