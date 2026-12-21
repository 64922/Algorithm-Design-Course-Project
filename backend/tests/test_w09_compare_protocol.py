from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from planning_support import budget, make_leg, sh_dt
from pydantic import ValidationError
from w09_compare_support import (
    FIXED_NOW,
    add_data_unavailable,
    evaluations_for,
    mark_option_unverified,
    one_way_plan,
    planning_result_for,
    snapshot_from_planning,
    three_option_plan,
    tradeoff_legs,
)

from app.agent.comparison_tool_handlers import build_comparison_handlers
from app.agent.comparison_tool_schemas import (
    CompareTripsData,
    CompareTripsInput,
    CompareTripsOutput,
)
from app.agent.tool_registry import AgentContext, create_tool_registry
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.planning.canvas import build_canvas
from app.planning.comparison_canvas import build_canvas_comparison
from app.planning.comparison_protocol import CanvasComparison
from app.planning.constraints import evaluate_option
from app.planning.enums import RecommendationTag
from app.planning.recommendation import recommend_trip_plan
from app.planning.result_sets import (
    PlanningResultSet,
    build_result_set,
    combine_result_sets,
    find_result_set,
    merge_result_sets,
    result_set_collection,
)
from app.planning.schemas import OptionSegment
from app.trips.enums import BudgetScope


def _context(
    snapshot: PlanningResultSet,
    *,
    trip_revision: int | None = None,
    allowed_sets: frozenset[uuid.UUID] | None = None,
) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_result_set_ids=(
            allowed_sets
            if allowed_sets is not None
            else frozenset({snapshot.result_set_id})
        ),
        allowed_option_ids=frozenset(
            row.option_id
            for row in snapshot.planning_result.recommendation.recommended
        ),
        trip_revisions={snapshot.plan_id: trip_revision or snapshot.revision},
        planning_sets=(snapshot,),
    )


def test_result_set_snapshot_strict_and_keeps_latest_three() -> None:
    plan, planning, _ = three_option_plan()
    snapshots = []
    for index in range(4):
        current_plan = plan.model_copy(update={"revision": index + 1})
        current_planning = planning.model_copy(
            update={"queried_at": FIXED_NOW + timedelta(minutes=index)}
        )
        snapshots.append(
            snapshot_from_planning(
                current_plan,
                current_planning,
                uuid.uuid5(uuid.NAMESPACE_URL, f"w09-set-{index}"),
            )
        )
    assert snapshots[0].expires_at - snapshots[0].queried_at == timedelta(minutes=30)
    with pytest.raises(ValidationError):
        PlanningResultSet.model_validate(
            {**snapshots[0].model_dump(mode="json"), "unknown": 1}
        )
    merged = {}
    for item in snapshots:
        merged = merge_result_sets(merged, [item])
    assert len(merged) == 3
    assert str(snapshots[0].result_set_id) not in merged
    assert list(merged) == [str(item.result_set_id) for item in snapshots[1:]]
    parsed = find_result_set(merged, snapshots[3].result_set_id)
    assert parsed is not None and parsed.revision == 4
    corrupt = {**merged, "bad": {"result_set_id": "not-a-uuid"}}
    parsed_corrupt = find_result_set(corrupt, snapshots[3].result_set_id)
    assert parsed_corrupt is not None and parsed_corrupt.revision == 4
    assert set(merge_result_sets(corrupt, [])) == {
        str(item.result_set_id) for item in snapshots[1:]
    }


def test_canvas_comparison_builds_three_two_one_zero_and_merged_tags() -> None:
    plan, planning, _ = three_option_plan()
    comparison = build_canvas_comparison(
        plan, planning, uuid.uuid4(), now=FIXED_NOW
    )
    assert comparison is not None
    assert comparison.adoptable is True
    assert comparison.unavailable_reason is None
    assert len(comparison.options) == 3
    assert comparison.feasible_count == 3
    assert set(comparison.pareto_option_ids) == {
        row.option_id for row in planning.recommendation.recommended
    }
    tags = [set(option.tags) for option in comparison.options]
    assert tags[0] == {
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
    }
    assert tags[1] == {RecommendationTag.FASTEST}
    assert tags[2] == {RecommendationTag.ALTERNATIVE}
    for option in comparison.options:
        assert option.adoptable is True
        assert option.unavailable_reason is None
        assert len(option.score_breakdowns) == 4
        assert all(len(item.dimensions) == 5 for item in option.score_breakdowns)
        assert len(option.segments) == 1
        assert option.segments[0].legs[0].arrival_at.tzinfo is not None

    two_plan = one_way_plan()
    two_evaluations = evaluations_for(two_plan, tradeoff_legs(2))
    two_planning = planning_result_for(two_plan, two_evaluations)
    two = build_canvas_comparison(two_plan, two_planning, uuid.uuid4(), now=FIXED_NOW)
    assert two is not None and len(two.options) == 2

    one_plan = one_way_plan()
    one_eval = evaluations_for(one_plan, tradeoff_legs(1))
    one_planning = planning_result_for(one_plan, one_eval)
    one = build_canvas_comparison(one_plan, one_planning, uuid.uuid4(), now=FIXED_NOW)
    assert one is not None and len(one.options) == 1

    empty_planning = planning_result_for(one_plan, [])
    zero = build_canvas_comparison(
        one_plan, empty_planning, uuid.uuid4(), now=FIXED_NOW
    )
    assert zero is not None
    assert zero.options == []
    assert zero.adoptable is False
    assert zero.unavailable_reason
    assert build_canvas_comparison(one_plan, None, uuid.uuid4()) is None
    canvas = build_canvas(
        one_plan,
        planning=one_planning,
        result_set_id=uuid.uuid4(),
        now=FIXED_NOW,
    )
    assert isinstance(canvas.comparison, CanvasComparison)
    assert canvas.comparison is not None and len(canvas.comparison.options) == 1
    legacy_dump = build_canvas(one_plan, result_set_id=None).model_dump(mode="json")
    assert legacy_dump["comparison"] is None


def test_missing_clock_falls_back_to_queried_at_not_wall_clock() -> None:
    plan, planning, _ = three_option_plan()
    # 固定查询时间为 2026-12-20；真实墙钟晚于 30 分钟 TTL，不能因此误判过期。
    comparison = build_canvas_comparison(plan, planning, uuid.uuid4())
    assert comparison is not None
    assert comparison.adoptable is True
    assert comparison.unavailable_reason is None
    canvas = build_canvas(plan, planning=planning, result_set_id=uuid.uuid4())
    assert canvas.comparison is not None
    assert canvas.comparison.adoptable is True
    snapshot = snapshot_from_planning(plan, planning)
    raw = {str(snapshot.result_set_id): snapshot.model_dump(mode="json")}
    assert result_set_collection((snapshot,)) == (snapshot,)
    assert result_set_collection(raw) == (snapshot,)
    combined = combine_result_sets(raw, (snapshot,))
    assert combined == (snapshot,)
    assert find_result_set(combined, snapshot.result_set_id) == snapshot


def test_comparison_budget_224_expired_data_unavailable_and_unknown_stock() -> None:
    unbudgeted = one_way_plan()
    expensive_leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G1124",
        price_fen=112400,
    )
    evaluation = evaluate_option(
        unbudgeted, [OptionSegment(segment_position=1, legs=[expensive_leg])]
    )
    planning = planning_result_for(unbudgeted, [evaluation])
    budgeted = unbudgeted.model_copy(
        update={"hard_budget": budget(90000, BudgetScope.TRIP_TOTAL)}
    )
    result_set_id = uuid.uuid4()
    comparison = build_canvas_comparison(
        budgeted, planning, result_set_id, now=FIXED_NOW
    )
    assert comparison is not None
    assert comparison.adoptable is False
    assert comparison.options[0].adoptable is False
    assert comparison.options[0].unavailable_reason is not None
    assert "¥224.00" in comparison.options[0].unavailable_reason
    assert comparison.unavailable_reason is not None
    assert "¥224.00" in comparison.unavailable_reason

    plan, tradeoff_planning, _ = three_option_plan()
    expired = build_canvas_comparison(
        plan,
        tradeoff_planning,
        uuid.uuid4(),
        now=FIXED_NOW + timedelta(minutes=31),
    )
    assert expired is not None and expired.adoptable is False
    assert "过期" in (expired.unavailable_reason or "")
    assert "重新查询" in (expired.unavailable_reason or "")

    unavailable = build_canvas_comparison(
        plan,
        add_data_unavailable(tradeoff_planning),
        uuid.uuid4(),
        now=FIXED_NOW,
    )
    assert unavailable is not None and unavailable.adoptable is False
    assert "查询失败" in (unavailable.unavailable_reason or "")
    assert "禁止采用" in (unavailable.unavailable_reason or "")

    snapshot = snapshot_from_planning(plan, tradeoff_planning)
    unknown = mark_option_unverified(snapshot, 1)
    unknown_comparison = build_canvas_comparison(
        unknown.plan,
        unknown.planning_result,
        unknown.result_set_id,
        now=FIXED_NOW,
    )
    assert unknown_comparison is not None
    assert unknown_comparison.options[1].adoptable is False
    assert "待核实" in (unknown_comparison.options[1].unavailable_reason or "")


def test_compare_and_recommend_handlers_real_results_and_strict_rejections(
    settings: Settings,
) -> None:
    plan, planning, _ = three_option_plan()
    snapshot = snapshot_from_planning(plan, planning)
    rows = planning.recommendation.recommended
    assert len(rows) == 3
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        compare_spec = registry.spec("compare_trips")
        recommend_spec = registry.spec("recommend_trips")
        assert compare_spec is not None and compare_spec.available and compare_spec.handler
        assert recommend_spec is not None and recommend_spec.available and recommend_spec.handler
        assert compare_spec.input_model is CompareTripsInput
        assert compare_spec.output_model is CompareTripsOutput

        context = _context(snapshot)
        requested = [rows[2].option_id, rows[0].option_id]
        compared = compare_spec.handler(
            CompareTripsInput(
                result_set_id=snapshot.result_set_id, option_ids=requested
            ),
            context,
        )
        assert compared.status.value == "SUCCESS"
        data: CompareTripsData = compared.data
        assert data.option_ids == requested
        assert data.price_differences_fen == [0, -10000]
        assert data.duration_differences_minutes == [0, 60]
        assert [item.option_id for item in data.options] == requested
        assert data.available_for_adoption is True
        assert data.comparison is not None
        assert [item.option_id for item in data.comparison.options] == requested
        assert data.comparison.options[1].price_difference_fen == -10000
        assert data.comparison.options[1].duration_difference_minutes == 60
        assert data.comparison.options[0].adoptable is True

        default_recommend = recommend_spec.handler(
            {"result_set_id": str(snapshot.result_set_id)}, context
        )
        assert default_recommend.status.value == "SUCCESS"
        default_data = default_recommend.data
        assert len(default_data.option_ids) == 3
        assert len(set(default_data.option_ids)) == len(default_data.option_ids)
        assert default_data.recommendation.profile.value == "COMPREHENSIVE"
        assert default_data.reasons

        economy = recommend_spec.handler(
            {
                "result_set_id": str(snapshot.result_set_id),
                "preferences": {"profile": "ECONOMY"},
            },
            context,
        )
        assert economy.status.value == "SUCCESS"
        assert economy.data.recommendation.profile.value == "ECONOMY"
        assert economy.data.recommendation.recommended[0].option_id == rows[0].option_id
        assert len(economy.data.option_ids) <= 3
        assert len(set(economy.data.option_ids)) == len(economy.data.option_ids)

        with pytest.raises(ValidationError):
            CompareTripsInput(
                result_set_id=snapshot.result_set_id,
                option_ids=[rows[0].option_id],
            )
        with pytest.raises(ValidationError):
            CompareTripsInput(
                result_set_id=snapshot.result_set_id,
                option_ids=[rows[0].option_id, rows[0].option_id],
            )

        unknown_option = compare_spec.handler(
            CompareTripsInput(
                result_set_id=snapshot.result_set_id,
                option_ids=[rows[0].option_id, uuid.uuid4()],
            ),
            context,
        )
        assert unknown_option.status.value == "CONFLICT"
        assert unknown_option.error.code == "UNAUTHORIZED_OBJECT"

        missing_id = uuid.uuid4()
        missing = compare_spec.handler(
            CompareTripsInput(
                result_set_id=missing_id, option_ids=requested
            ),
            _context(
                snapshot,
                allowed_sets=frozenset({snapshot.result_set_id, missing_id}),
            ),
        )
        assert missing.status.value == "CONFLICT"
        assert missing.error.code == "RESULT_SET_NOT_FOUND"

        unauthorized = compare_spec.handler(
            CompareTripsInput(
                result_set_id=snapshot.result_set_id, option_ids=requested
            ),
            _context(snapshot, allowed_sets=frozenset({uuid.uuid4()})),
        )
        assert unauthorized.status.value == "CONFLICT"
        assert unauthorized.error.code == "UNAUTHORIZED_OBJECT"

        default_denied = compare_spec.handler(
            CompareTripsInput(
                result_set_id=snapshot.result_set_id, option_ids=requested
            ),
            _context(snapshot, allowed_sets=frozenset()),
        )
        assert default_denied.status.value == "CONFLICT"
        assert default_denied.error.code == "UNAUTHORIZED_OBJECT"

        stale_revision = compare_spec.handler(
            CompareTripsInput(
                result_set_id=snapshot.result_set_id, option_ids=requested
            ),
            _context(snapshot, trip_revision=snapshot.revision + 1),
        )
        assert stale_revision.status.value == "CONFLICT"
        assert stale_revision.error.code == "RESULT_SET_NOT_FOUND"

        late_clock = build_comparison_handlers(
            database, lambda: FIXED_NOW + timedelta(minutes=31)
        )
        expired = late_clock["compare_trips"](
            CompareTripsInput(
                result_set_id=snapshot.result_set_id, option_ids=requested
            ),
            context,
        )
        assert expired.status.value == "SUCCESS"
        assert expired.data.options
        assert expired.data.available_for_adoption is False
        assert "过期" in (expired.data.unavailable_reason or "")

        failed_snapshot = snapshot_from_planning(
            plan, add_data_unavailable(planning)
        )
        failed = compare_spec.handler(
            CompareTripsInput(
                result_set_id=failed_snapshot.result_set_id,
                option_ids=requested,
            ),
            _context(failed_snapshot),
        )
        assert failed.status.value == "SUCCESS"
        assert failed.data.available_for_adoption is False
        assert "查询失败" in (failed.data.unavailable_reason or "")
    finally:
        database.dispose()


def test_recommend_without_feasible_keeps_relaxation_not_fabricated(
    settings: Settings,
) -> None:
    plan = one_way_plan(budget_fen=90000)
    leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G1124",
        price_fen=112400,
    )
    evaluation = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])
    recommendation = recommend_trip_plan(
        plan,
        [evaluation],
        options_by_segment={1: [[leg]]},
    )
    planning = planning_result_for(
        plan, [evaluation], recommendation=recommendation
    )
    assert planning.recommendation is not None
    assert planning.recommendation.relaxation is not None
    assert planning.recommendation.relaxation.minimum_budget_increment_fen == 22400
    snapshot = build_result_set(plan, planning, uuid.uuid4())
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        handlers = build_comparison_handlers(database, lambda: FIXED_NOW)
        result = handlers["recommend_trips"](
            {
                "result_set_id": str(snapshot.result_set_id),
                "preferences": {"profile": "ECONOMY"},
            },
            _context(snapshot),
        )
        assert result.status.value == "SUCCESS"
        assert result.data.recommendation is not None
        assert result.data.recommendation.status is planning.recommendation.status
        assert (
            result.data.recommendation.relaxation
            == planning.recommendation.relaxation
        )
        assert result.data.option_ids == []
    finally:
        database.dispose()
