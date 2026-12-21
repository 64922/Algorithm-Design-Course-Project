from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from planning_support import make_train, offer
from w08_plan_canvas_support import FIXED_NOW, fake_plan, prepare_database

from app.core.time import SHANGHAI_TZ, to_utc
from app.database.session import Database
from app.planning.modification import modify_trip
from app.planning.result_sets import build_result_set
from app.planning.service import PlanningService
from app.railway.enums import SeatType
from app.railway.schemas import Train
from app.trips import service as trips_service
from app.trips.enums import BudgetScope, TripType
from app.trips.schemas import TripDraft


class FixedFareLookup:
    """受控固定价格候选：336/281/369 元单人单段，2 人往返合计 1344/1124/1476。"""

    def __init__(self) -> None:
        self.specs = (
            ("G1336", 33600, timedelta(hours=3)),
            ("G1281", 28100, timedelta(hours=6)),
            ("G1369", 36900, timedelta(hours=2)),
        )

    def find_trains_between(
        self,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        train_types: list[Any] | None = None,
        seat_types: list[Any] | None = None,
    ) -> list[Train]:
        local_day = to_utc(departure_from).astimezone(SHANGHAI_TZ).date()
        if (origin, destination) not in {("武汉", "上海"), ("上海", "武汉")}:
            return []
        codes = {
            ("武汉", "上海"): ("WHN", "AOH"),
            ("上海", "武汉"): ("AOH", "WHN"),
        }[origin, destination]
        departure = datetime.combine(
            local_day, time(8, 0), tzinfo=SHANGHAI_TZ
        ).astimezone(UTC)
        if not departure_from <= departure < departure_to:
            return []
        trains: list[Train] = []
        for train_number, price_fen, duration in self.specs:
            trains.append(
                make_train(
                    train_number,
                    codes[0],
                    codes[1],
                    departure,
                    departure + duration,
                    seats=[
                        offer(
                            SeatType.SECOND_CLASS,
                            price_fen,
                            20,
                            passenger_count=passenger_count,
                        )
                    ],
                    queried_at=FIXED_NOW,
                )
            )
        return trains


def _train_numbers(plan, position: int) -> list[str]:
    segment = next(item for item in plan.segments if item.position == position)
    return [
        leg.service_snapshot.train_number
        for leg in sorted(segment.legs, key=lambda item: item.position)
    ]


def test_fixed_fare_sample_full_backend_adoption_and_followup(
    settings,
) -> None:
    prepare_database(settings)
    database = Database(settings)
    try:
        lookup = FixedFareLookup()
        service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
                passenger_count=2,
            )
            planning = service.plan_trip(plan.model_copy(update={"hard_budget": None}))
            assert planning.recommendation is not None
            rows = planning.recommendation.recommended
            assert len(rows) == 3
            by_total = {
                row.evaluation.total_price_fen: row for row in rows
            }
            assert set(by_total) == {134400, 112400, 147600}
            first = by_total[134400]
            second = by_total[112400]
            third = by_total[147600]
            assert first.evaluation.per_passenger_total_fen == 67200
            assert second.evaluation.per_passenger_total_fen == 56200
            assert third.evaluation.per_passenger_total_fen == 73800
            # 采用前按第一套候选保存当前计划。
            selected_legs = {
                segment.segment_position: segment.legs
                for segment in first.evaluation.option.segments
            }
            segments = [
                segment.model_copy(
                    update={"legs": selected_legs[segment.position]}
                )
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
            uuid.NAMESPACE_URL,
            f"railmind:fixed-sample:{saved.id}:{saved.revision}",
        )
        snapshot = build_result_set(saved, planning, result_set_id)
        assert snapshot.queried_at == FIXED_NOW
        assert snapshot.expires_at == FIXED_NOW + timedelta(minutes=30)

        # 第一套（1344）去程 + 第二套（1124）返程 = 1234 元，经真实 adopting 用例。
        with database.session() as session:
            combined = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=1,
                changes={
                    "selection": {
                        "result_set_id": str(snapshot.result_set_id),
                        "segment_option_ids": [
                            str(first.option_id),
                            str(second.option_id),
                        ],
                    }
                },
                planning_service=service,
                planning_sets=(snapshot,),
                now=None,
            )
        assert combined.plan.revision == 2
        assert combined.canvas.total_price_fen == 123400
        assert combined.canvas.per_passenger_fen == 61700
        assert _train_numbers(combined.plan, 1) == ["G1336"]
        assert _train_numbers(combined.plan, 2) == ["G1281"]
        assert combined.result_set_id != snapshot.result_set_id
        assert combined.canvas.result_set_id == combined.result_set_id
        assert combined.canvas.comparison is not None
        assert combined.canvas.comparison.revision == 2
        assert combined.canvas.comparison.result_set_id == combined.result_set_id
        assert len(combined.canvas.comparison.options) == 3
        assert combined.canvas.comparison.adoptable is True
        assert combined.planning_result.recommendation is not None
        assert combined.planning_result.recommendation.plan_revision == 2
        latest_snapshot = build_result_set(
            combined.plan, combined.planning_result, combined.result_set_id
        )
        with database.session() as session:
            adopted = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=2,
                changes={
                    "selection": {
                        "result_set_id": str(latest_snapshot.result_set_id),
                        "option_id": str(third.option_id),
                    }
                },
                planning_service=service,
                planning_sets=(snapshot, latest_snapshot),
                now=FIXED_NOW,
            )
            assert adopted.plan.revision == 3
            assert adopted.canvas.total_price_fen == 147600
            assert _train_numbers(adopted.plan, 1) == ["G1369"]
            assert _train_numbers(adopted.plan, 2) == ["G1369"]
            adopted_snapshot = build_result_set(
                adopted.plan, adopted.planning_result, adopted.result_set_id
            )
            followup = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=3,
                changes={
                    "budget": {"amount_fen": 180000, "scope": "TRIP_TOTAL"}
                },
                planning_service=service,
                planning_sets=(snapshot, latest_snapshot, adopted_snapshot),
                now=FIXED_NOW,
            )
            assert followup.plan.revision == 4
            assert _train_numbers(followup.plan, 1) == ["G1369"]
            assert _train_numbers(followup.plan, 2) == ["G1369"]
            assert followup.canvas.total_price_fen == 147600
            assert followup.canvas.comparison is not None
            assert followup.canvas.comparison.revision == 4
            assert followup.canvas.comparison.adoptable is True
            assert followup.planning_result.recommendation is not None
            assert followup.planning_result.recommendation.plan_revision == 4
            stored = trips_service.get_trip(session, saved.id)
            assert stored.revision == 4
            assert stored.hard_budget is not None
            assert stored.hard_budget.scope is BudgetScope.TRIP_TOTAL
            assert stored.hard_budget.amount_fen == 180000
    finally:
        database.dispose()
