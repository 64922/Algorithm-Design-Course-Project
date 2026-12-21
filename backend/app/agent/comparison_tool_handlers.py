"""compare_trips / recommend_trips 真实 handler：基于会话结果集快照，不伪造成功。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent.comparison_tool_schemas import (
    CompareTripsData,
    CompareTripsInput,
    CompareTripsOutput,
)
from app.agent.recommend_tool_schemas import (
    RecommendTripsData,
    RecommendTripsInput,
    RecommendTripsOutput,
)
from app.conversation.models import ConversationState
from app.planning.comparison_canvas import build_canvas_comparison
from app.planning.comparison_protocol import CanvasComparison, ComparisonOption
from app.planning.recommendation import recommend_trip_plan
from app.planning.result_sets import PlanningResultSet, find_result_set
from app.planning.schemas import PlanningResult, RecommendedOption
from app.tool_contract import ToolStatus, error_result

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _failure(
    output_model: type[BaseModel],
    *,
    code: str,
    message: str,
) -> BaseModel:
    return error_result(output_model, ToolStatus.CONFLICT, code, message, False)


def _load_from_db(
    database: Any, conversation_id: uuid.UUID
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    with database.session() as session:
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        if row is None:
            return {}, None
        focus = dict(row.focus or {})
        raw_sets = focus.get("planning_result_sets")
        active = focus.get("active_plan")
        return (
            dict(raw_sets) if isinstance(raw_sets, dict) else {},
            dict(active) if isinstance(active, dict) else None,
        )


def _resolve_snapshot(
    database: Any,
    context: AgentContext,
    result_set_id: uuid.UUID,
) -> tuple[PlanningResultSet | None, tuple[str, str] | None]:
    if context.allowed_result_set_ids and result_set_id not in context.allowed_result_set_ids:
        return None, ("UNAUTHORIZED_OBJECT", "结果集不属于当前会话或执行上下文")
    snapshot = find_result_set(context.planning_sets, result_set_id)
    active_plan: dict[str, Any] | None = None
    if snapshot is None:
        try:
            raw_sets, active_plan = _load_from_db(database, context.conversation_id)
        except SQLAlchemyError:
            return None, ("DATA_SOURCE_UNAVAILABLE", "本地会话状态暂不可用，请稍后重试")
        snapshot = find_result_set(raw_sets, result_set_id)
    if snapshot is None:
        return None, ("RESULT_SET_NOT_FOUND", "结果集不存在或已过期，请重新查询或对比方案")
    bound_revision = context.trip_revisions.get(snapshot.plan_id)
    if bound_revision is not None and bound_revision != snapshot.revision:
        return None, ("RESULT_SET_NOT_FOUND", "结果集不属于当前计划版本，请重新查询或对比方案")
    if active_plan is not None:
        active_trip = active_plan.get("trip_id")
        active_revision = active_plan.get("revision")
        if (
            isinstance(active_trip, str)
            and active_trip == str(snapshot.plan_id)
            and isinstance(active_revision, int)
            and not isinstance(active_revision, bool)
            and active_revision != snapshot.revision
        ):
            return None, ("RESULT_SET_NOT_FOUND", "结果集不属于当前计划版本，请重新查询或对比方案")
    return snapshot, None


def _subset_comparison(
    base: CanvasComparison,
    rows: list[RecommendedOption],
    price_differences: list[int | None],
    duration_differences: list[int | None],
) -> CanvasComparison:
    by_id = {option.option_id: option for option in base.options}
    selected: list[ComparisonOption] = []
    for index, row in enumerate(rows):
        option = by_id.get(row.option_id)
        if option is None:
            continue
        price_diff = price_differences[index]
        duration_diff = duration_differences[index]
        selected.append(
            option.model_copy(
                update={
                    "price_difference_fen": (
                        price_diff if price_diff is not None else option.price_difference_fen
                    ),
                    "duration_difference_minutes": (
                        duration_diff
                        if duration_diff is not None
                        else option.duration_difference_minutes
                    ),
                }
            )
        )
    unavailable_reason: str | None
    if not base.adoptable:
        adoptable = False
        unavailable_reason = base.unavailable_reason
    elif not selected:
        adoptable = False
        unavailable_reason = "暂无可比较候选，请先查询或重新规划方案。"
    elif any(item.adoptable for item in selected):
        adoptable = True
        unavailable_reason = None
    else:
        adoptable = False
        first_reason = next(
            (item.unavailable_reason for item in selected if item.unavailable_reason),
            None,
        )
        unavailable_reason = first_reason or "当前候选均不可采用，请调整条件后重新查询。"
    return base.model_copy(
        update={
            "options": selected,
            "pareto_option_ids": [
                option_id
                for option_id in base.pareto_option_ids
                if any(item.option_id == option_id for item in selected)
            ],
            "adoptable": adoptable,
            "unavailable_reason": unavailable_reason,
        }
    )


def build_comparison_handlers(
    database: Any,
    clock: Callable[[], datetime],
) -> dict[str, ToolHandler]:
    def compare_trips_handler(payload: Any, context: AgentContext) -> BaseModel:
        request = CompareTripsInput.model_validate(payload)
        snapshot, failure = _resolve_snapshot(
            database, context, request.result_set_id
        )
        if failure is not None:
            return _failure(CompareTripsOutput, code=failure[0], message=failure[1])
        assert snapshot is not None
        recommendation = snapshot.planning_result.recommendation
        candidates = (
            {row.option_id: row for row in recommendation.recommended}
            if recommendation is not None
            else {}
        )
        if any(option_id not in candidates for option_id in request.option_ids):
            return _failure(
                CompareTripsOutput,
                code="UNAUTHORIZED_OBJECT",
                message="所选方案不属于同一结果集推荐候选，请重新对比方案",
            )
        rows = [candidates[option_id] for option_id in request.option_ids]
        base = build_canvas_comparison(
            snapshot.plan,
            snapshot.planning_result,
            snapshot.result_set_id,
            now=_utc(clock()),
        )
        assert base is not None
        baseline_price = rows[0].evaluation.total_price_fen
        baseline_duration = rows[0].evaluation.total_travel_minutes
        price_differences: list[int | None] = []
        duration_differences: list[int | None] = []
        for row in rows:
            price = row.evaluation.total_price_fen
            duration = row.evaluation.total_travel_minutes
            price_differences.append(
                None if price is None or baseline_price is None else price - baseline_price
            )
            duration_differences.append(
                None
                if duration is None or baseline_duration is None
                else duration - baseline_duration
            )
        comparison = _subset_comparison(
            base, rows, price_differences, duration_differences
        )
        return CompareTripsOutput(
            status=ToolStatus.SUCCESS,
            data=CompareTripsData(
                result_set_id=snapshot.result_set_id,
                option_ids=list(request.option_ids),
                price_differences_fen=price_differences,
                duration_differences_minutes=duration_differences,
                options=rows,
                comparison=comparison,
                available_for_adoption=comparison.adoptable,
                unavailable_reason=comparison.unavailable_reason,
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def recommend_trips_handler(payload: Any, context: AgentContext) -> BaseModel:
        request = RecommendTripsInput.model_validate(payload)
        snapshot, failure = _resolve_snapshot(
            database, context, request.result_set_id
        )
        if failure is not None:
            return _failure(RecommendTripsOutput, code=failure[0], message=failure[1])
        assert snapshot is not None
        planning: PlanningResult = snapshot.planning_result
        recommendation = planning.recommendation
        if request.preferences is not None:
            feasible = list(planning.feasible)
            if feasible:
                information_gaps = [
                    gap.message
                    for gap in planning.coverage_gaps
                    if gap.severity.value == "UNVERIFIED"
                ]
                recommendation = recommend_trip_plan(
                    snapshot.plan,
                    feasible,
                    preferences=request.preferences,
                    source=planning.source,
                    information_gaps=information_gaps,
                )
        option_ids: list[uuid.UUID] = []
        reasons: list[str] = []
        if recommendation is not None:
            for row in recommendation.recommended:
                if row.option_id not in option_ids:
                    option_ids.append(row.option_id)
                for reason in row.reasons:
                    if reason.message not in reasons:
                        reasons.append(reason.message)
        option_ids = option_ids[:3]
        return RecommendTripsOutput(
            status=ToolStatus.SUCCESS,
            data=RecommendTripsData(
                result_set_id=snapshot.result_set_id,
                option_ids=option_ids,
                reasons=reasons,
                recommendation=recommendation,
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    return {
        "compare_trips": compare_trips_handler,
        "recommend_trips": recommend_trips_handler,
    }


__all__ = ["build_comparison_handlers"]
