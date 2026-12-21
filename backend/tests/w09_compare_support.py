from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.constraints import evaluate_option
from app.planning.enums import CoverageMode, GapSeverity, IssueCode
from app.planning.recommendation import recommend_trip_plan
from app.planning.result_sets import PlanningResultSet, build_result_set
from app.planning.schemas import (
    OptionEvaluation,
    OptionSegment,
    PlanningResult,
    RecommendationResult,
    SearchGap,
    SearchScope,
)
from app.railway.enums import AvailabilityStatus, DataSource
from app.trips import service as trips_service
from app.trips.enums import BudgetScope, TripType
from app.trips.schemas import TripDraft

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
PLAN_ID = uuid.uuid5(uuid.NAMESPACE_URL, "railmind:test:w09-plan")


def one_way_plan(
    *,
    passengers: int = 1,
    budget_fen: int | None = None,
    plan_id: uuid.UUID | None = None,
):
    segments = [
        make_segment(
            1,
            city_location("武汉"),
            city_location("上海"),
            date(2026, 12, 25),
        )
    ]
    return make_plan(
        segments,
        passengers=make_passengers(passengers),
        plan_id=plan_id or PLAN_ID,
        hard_budget=(
            budget(budget_fen, BudgetScope.TRIP_TOTAL)
            if budget_fen is not None
            else None
        ),
    )


def tradeoff_legs(count: int = 3):
    all_legs = [
        make_leg(
            "HKN",
            "AOH",
            sh_dt(25, 8),
            sh_dt(25, 11),
            train_number="G1001",
            price_fen=10000,
        ),
        make_leg(
            "HKN",
            "AOH",
            sh_dt(25, 8),
            sh_dt(25, 10),
            train_number="G1002",
            price_fen=20000,
        ),
        make_leg(
            "HKN",
            "AOH",
            sh_dt(25, 8),
            sh_dt(25, 9),
            train_number="G1003",
            price_fen=30000,
        ),
    ]
    return all_legs[:count]


def evaluations_for(plan, legs):
    return [
        evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])
        for leg in legs
    ]


def planning_result_for(
    plan,
    evaluations: list[OptionEvaluation],
    *,
    recommendation: RecommendationResult | None = None,
    gaps: tuple[SearchGap, ...] = (),
) -> PlanningResult:
    feasible = [item for item in evaluations if item.verdict.value == "FEASIBLE"]
    conflicts = [item for item in evaluations if item.verdict.value == "CONFLICT"]
    unverified = [item for item in evaluations if item.verdict.value == "UNVERIFIED"]
    resolved = recommendation or recommend_trip_plan(plan, evaluations)
    return PlanningResult(
        feasible=feasible,
        conflicts=conflicts,
        unverified=unverified,
        coverage_gaps=list(gaps),
        search_scope=SearchScope(
            coverage_mode=CoverageMode.DIRECT_ONLY,
            direct_only=False,
            compare_transfers_requested=False,
            expanded_segment_positions=[],
            segments=[],
            source=DataSource.LOCAL_SIMULATED,
            queried_at=FIXED_NOW,
            coverage_note="已查范围：直达；数据来源 LOCAL_SIMULATED 本地模拟",
        ),
        source=DataSource.LOCAL_SIMULATED,
        queried_at=FIXED_NOW,
        disclaimer="结果仅基于已查范围与 LOCAL_SIMULATED 本地模拟数据，不宣称全网最优。",
        recommendation=resolved,
    )


def three_option_plan(*, budget_fen: int | None = None, passengers: int = 1):
    plan = one_way_plan(budget_fen=budget_fen, passengers=passengers)
    legs = tradeoff_legs(3)
    unbudgeted = plan.model_copy(update={"hard_budget": None})
    evaluations = evaluations_for(unbudgeted, legs)
    planning = planning_result_for(unbudgeted, evaluations)
    return plan, planning, legs


def snapshot_from_planning(
    plan,
    planning: PlanningResult,
    result_set_id: uuid.UUID | None = None,
) -> PlanningResultSet:
    rsid = result_set_id or uuid.uuid5(uuid.NAMESPACE_URL, f"rs:{plan.id}:{plan.revision}")
    return build_result_set(plan, planning, rsid)


def local_round_trip(database, *, budget_fen: int | None = 200000):
    from w08_plan_canvas_support import fake_plan

    from app.planning.service import PlanningService
    from app.trips.seed import seed_passengers

    with database.session() as session:
        seed_passengers(session)
        plan = fake_plan(
            session,
            trip_type=TripType.ROUND_TRIP,
            segments=[
                ("武汉", "上海", date(2026, 12, 25)),
                ("上海", "武汉", date(2026, 12, 26)),
            ],
            passenger_count=2,
        )
        if budget_fen is not None:
            plan = plan.model_copy(
                update={
                    "hard_budget": budget(budget_fen, BudgetScope.TRIP_TOTAL)
                }
            )
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        planning = service.plan_trip(plan.model_copy(update={"hard_budget": None}))
        assert planning.recommendation is not None
        assert len(planning.recommendation.recommended) >= 2
        selected = planning.recommendation.recommended[0].evaluation
        legs = {
            segment.segment_position: segment.legs
            for segment in selected.option.segments
        }
        segments = [
            segment.model_copy(update={"legs": legs[segment.position]})
            for segment in plan.segments
        ]
        draft = TripDraft(
            title=plan.title,
            trip_type=plan.trip_type,
            status=plan.status,
            passenger_ids=[item.id for item in plan.passengers],
            segments=segments,
            hard_budget=plan.hard_budget,
            preferred_budget=plan.preferred_budget,
            constraints=plan.constraints,
        )
        saved = trips_service.create_trip(
            session, draft, trip_id=plan.id, now=FIXED_NOW
        )
    result_set_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"railmind:planning:{saved.id}:{saved.revision}"
    )
    snapshot = build_result_set(saved, planning, result_set_id)
    return saved, planning, snapshot


def add_data_unavailable(planning: PlanningResult) -> PlanningResult:
    gap = SearchGap(
        code=IssueCode.DATA_UNAVAILABLE,
        severity=GapSeverity.UNVERIFIED,
        message="在线查询失败：数据不可用，待核实",
    )
    return planning.model_copy(update={"coverage_gaps": [*planning.coverage_gaps, gap]})


def mark_option_unverified(snapshot: PlanningResultSet, index: int = 1) -> PlanningResultSet:
    cloned = snapshot.model_copy(deep=True)
    recommendation = cloned.planning_result.recommendation
    assert recommendation is not None
    row = recommendation.recommended[index]
    for segment in row.evaluation.option.segments:
        for leg in segment.legs:
            leg.service_snapshot.availability = AvailabilityStatus.UNKNOWN
            leg.service_snapshot.remaining = None
    return cloned


__all__ = [
    "FIXED_NOW",
    "add_data_unavailable",
    "evaluations_for",
    "local_round_trip",
    "mark_option_unverified",
    "one_way_plan",
    "planning_result_for",
    "snapshot_from_planning",
    "three_option_plan",
    "tradeoff_legs",
]
