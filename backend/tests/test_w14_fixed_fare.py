from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from planning_support import make_train, offer
from w08_plan_canvas_support import FIXED_NOW, fake_plan, prepare_database

from app.core.config import Settings
from app.core.time import SHANGHAI_TZ, to_utc
from app.database.session import Database
from app.planning.modification import modify_trip
from app.planning.result_sets import build_result_set
from app.planning.service import PlanningService
from app.railway.enums import SeatType
from app.railway.schemas import Train
from app.trips import service as trips_service
from app.trips.enums import BudgetScope, TripType
from app.trips.schemas import BudgetSpec, TripDraft


class _FixedFareLookup:
    """受控固定票价：单人单段 336／281／369 元，双人往返 1344／1124／1476 元。"""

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
        codes = {
            ("武汉", "上海"): ("WHN", "AOH"),
            ("上海", "武汉"): ("AOH", "WHN"),
        }
        if (origin, destination) not in codes:
            return []
        origin_code, destination_code = codes[origin, destination]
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
                    origin_code,
                    destination_code,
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


def _trains(plan: Any) -> list[list[str]]:
    segments = sorted(plan.segments, key=lambda item: item.position)
    return [
        [
            leg.service_snapshot.train_number
            for leg in sorted(segment.legs, key=lambda item: item.position)
        ]
        for segment in segments
    ]


def test_fixed_fare_sample_and_return_change(
    settings: Settings,
) -> None:
    prepare_database(settings)
    database = Database(settings)
    try:
        service = PlanningService(railway=_FixedFareLookup(), clock=lambda: FIXED_NOW)
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
                passenger_count=2,
            ).model_copy(
                update={
                    "hard_budget": BudgetSpec(
                        amount_fen=150000, scope=BudgetScope.TRIP_TOTAL
                    )
                }
            )
            planning = service.plan_trip(plan)
            assert planning.recommendation is not None
            rows = planning.recommendation.recommended
            assert len(rows) == 3
            by_total = {row.evaluation.total_price_fen: row for row in rows}
            assert set(by_total) == {134400, 112400, 147600}
            first = by_total[134400]
            second = by_total[112400]
            third = by_total[147600]
            assert first.evaluation.per_passenger_total_fen == 67200
            assert second.evaluation.per_passenger_total_fen == 56200
            assert third.evaluation.per_passenger_total_fen == 73800
            selected_legs = {
                segment.segment_position: segment.legs
                for segment in first.evaluation.option.segments
            }
            segments = [
                segment.model_copy(update={"legs": selected_legs[segment.position]})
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
            uuid.NAMESPACE_URL, f"railmind:fixed-sample:{saved.id}:{saved.revision}"
        )
        snapshot = build_result_set(saved, planning, result_set_id)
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
        assert combined.canvas.total_price_fen == 123400
        assert combined.canvas.per_passenger_fen == 61700
        assert _trains(combined.plan) == [["G1336"], ["G1281"]]
        combined_snapshot = build_result_set(
            combined.plan, combined.planning_result, combined.result_set_id
        )
        with database.session() as session:
            changed = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=2,
                changes={
                    "selection": {
                        "result_set_id": str(combined_snapshot.result_set_id),
                        "segment_option_ids": [
                            str(first.option_id),
                            str(third.option_id),
                        ],
                    }
                },
                planning_service=service,
                planning_sets=(snapshot, combined_snapshot),
                now=FIXED_NOW,
            )
        assert changed.plan.revision == 3
        assert changed.canvas.total_price_fen == 141000
        assert _trains(changed.plan) == [["G1336"], ["G1369"]]
        with database.session() as session:
            tight = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
                passenger_count=2,
            ).model_copy(
                update={
                    "hard_budget": BudgetSpec(
                        amount_fen=90000, scope=BudgetScope.TRIP_TOTAL
                    )
                }
            )
            no_solution = service.plan_trip(tight)
        assert no_solution.feasible == []
        assert no_solution.recommendation is not None
        relaxation = no_solution.recommendation.relaxation
        assert relaxation is not None
        assert relaxation.minimum_budget_increment_fen == 22400
        assert any("224.00" in suggestion.message for suggestion in relaxation.suggestions)
    finally:
        database.dispose()
