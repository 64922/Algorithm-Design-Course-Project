from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import text

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.planning.result_sets import PlanningResultSet, build_result_set
from app.planning.schemas import OptionEvaluation, PlanningResult
from app.planning.service import PlanningService
from app.railway.seed import seed_simulated_railway
from app.railway.service import RailwayQueryService
from app.ticketing.schemas import PrepareBookingInput
from app.ticketing.service import prepare_booking
from app.trips import service as trips_service
from app.trips.enums import TripStatus, TripType
from app.trips.schemas import (
    PassengerRecord,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripDraft,
    TripPlan,
)
from app.trips.seed import seed_passengers

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


@dataclass
class TicketingEnv:
    database: Database
    passengers: list[PassengerRecord]
    plan: TripPlan
    planning_result: PlanningResult
    result_set: PlanningResultSet
    option_id: uuid.UUID

    def close(self) -> None:
        self.database.dispose()

    def request(
        self,
        *,
        passenger_ids: list[uuid.UUID] | None = None,
        option_id: uuid.UUID | None = None,
        revision: int | None = None,
        segment_positions: list[int] | None = None,
    ) -> PrepareBookingInput:
        return PrepareBookingInput(
            trip_id=self.plan.id,
            revision=self.plan.revision if revision is None else revision,
            option_id=self.option_id if option_id is None else option_id,
            passenger_ids=(
                [item.id for item in self.passengers]
                if passenger_ids is None
                else passenger_ids
            ),
            segment_positions=segment_positions,
        )


def _location(city: str) -> SegmentLocation:
    return SegmentLocation(kind="CITY", city=city)


def _pick_transfer_evaluation(result: PlanningResult) -> OptionEvaluation | None:
    for evaluation in result.feasible:
        if any(len(segment.legs) == 2 for segment in evaluation.option.segments):
            return evaluation
    if result.recommendation is not None:
        for row in result.recommendation.recommended:
            if any(len(segment.legs) == 2 for segment in row.evaluation.option.segments):
                return row.evaluation
    return None


def build_ticketing_env(
    settings: Settings,
    *,
    mode: str = "round_trip",
    passenger_count: int = 2,
    now: datetime = NOW,
) -> TicketingEnv:
    """用真实本地模拟车次与规划服务构造可购票的计划和结果集快照。"""

    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_passengers(session)
        seed_simulated_railway(
            session, start_date=date(2026, 12, 24), end_date=date(2026, 12, 27)
        )
        passengers = trips_service.list_passengers(session)[:passenger_count]
    if mode == "transfer":
        segments = [
            PlanSegment(
                position=1,
                origin=_location("北京"),
                destination=_location("上海"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 25)),
            )
        ]
        trip_type = TripType.ONE_WAY
        title = "北京至上海换乘"
    elif mode == "one_way":
        segments = [
            PlanSegment(
                position=1,
                origin=_location("武汉"),
                destination=_location("上海"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 25)),
            )
        ]
        trip_type = TripType.ONE_WAY
        title = "武汉至上海单程"
    else:
        segments = [
            PlanSegment(
                position=1,
                origin=_location("武汉"),
                destination=_location("上海"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 25)),
            ),
            PlanSegment(
                position=2,
                origin=_location("上海"),
                destination=_location("武汉"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 26)),
            ),
        ]
        trip_type = TripType.ROUND_TRIP
        title = "武汉至上海往返"
    plan_id = uuid.uuid4()
    draft_plan = TripPlan(
        id=plan_id,
        title=title,
        trip_type=trip_type,
        status=TripStatus.DRAFT,
        passengers=passengers,
        segments=segments,
        revision=1,
        created_at=now,
        updated_at=now,
    )
    railway = RailwayQueryService(database, clock=lambda: now)
    planning = PlanningService(database, clock=lambda: now, railway=railway)
    planning_result = planning.plan_trip(
        draft_plan, compare_transfers=(mode == "transfer")
    )
    with database.session() as session:
        created = trips_service.create_trip(
            session,
            TripDraft(
                title=title,
                trip_type=trip_type,
                status=TripStatus.DRAFT,
                passenger_ids=[item.id for item in passengers],
                segments=segments,
            ),
            trip_id=plan_id,
            now=now,
        )
    result_set = build_result_set(created, planning_result, uuid.uuid4())
    if mode == "transfer":
        evaluation = _pick_transfer_evaluation(planning_result)
        assert evaluation is not None, "本地模拟数据应包含同站换乘候选"
        option_id = evaluation.option.option_id
    elif planning_result.recommendation is not None and planning_result.recommendation.recommended:
        option_id = planning_result.recommendation.recommended[0].option_id
    else:
        option_id = planning_result.feasible[0].option.option_id
    return TicketingEnv(
        database=database,
        passengers=passengers,
        plan=created,
        planning_result=planning_result,
        result_set=result_set,
        option_id=option_id,
    )


def replace_result_set(
    env: TicketingEnv, planning_result: PlanningResult
) -> PlanningResultSet:
    return build_result_set(env.plan, planning_result, env.result_set.result_set_id)


def mutate_option_evaluation(
    env: TicketingEnv,
    *,
    remaining: int | None | object = ...,
    price_fen: int | None | object = ...,
    source: object | None = None,
    candidate_id: uuid.UUID | None = None,
) -> PlanningResultSet:
    """构造指定条件的规划结果集变体，用于验证报价拒绝逻辑。"""

    planning = env.planning_result.model_copy(deep=True)
    target_id = env.option_id

    def mutate_evaluation(evaluation: OptionEvaluation) -> OptionEvaluation:
        if evaluation.option.option_id != target_id:
            return evaluation
        new_segments = []
        for segment in evaluation.option.segments:
            new_legs = []
            for leg in segment.legs:
                snapshot = leg.service_snapshot.model_copy(deep=True)
                updates: dict[str, object] = {}
                if remaining is not ...:
                    updates["remaining"] = remaining
                    if remaining is None:
                        from app.railway.enums import AvailabilityStatus

                        updates["availability"] = AvailabilityStatus.UNKNOWN
                if candidate_id is not None:
                    updates["candidate_id"] = candidate_id
                if updates:
                    snapshot = snapshot.model_copy(update=updates)
                leg_updates: dict[str, object] = {"service_snapshot": snapshot}
                if price_fen is not ...:
                    leg_updates["price_fen"] = price_fen
                if source is not None:
                    leg_updates["source"] = source
                new_legs.append(leg.model_copy(update=leg_updates))
            new_segments.append(segment.model_copy(update={"legs": new_legs}))
        new_option = evaluation.option.model_copy(update={"segments": new_segments})
        return evaluation.model_copy(update={"option": new_option})

    if planning.recommendation is not None:
        rows = [
            row.model_copy(update={"evaluation": mutate_evaluation(row.evaluation)})
            for row in planning.recommendation.recommended
        ]
        planning = planning.model_copy(
            update={
                "recommendation": planning.recommendation.model_copy(
                    update={"recommended": rows}
                )
            }
        )
    planning = planning.model_copy(
        update={"feasible": [mutate_evaluation(item) for item in planning.feasible]}
    )
    return build_result_set(env.plan, planning, env.result_set.result_set_id)


def online_result_set(env: TicketingEnv) -> PlanningResultSet:
    from app.railway.enums import DataSource

    online_set = mutate_option_evaluation(
        env, source=DataSource.ONLINE_JISU, candidate_id=uuid.uuid4()
    )
    return replace_result_set(
        env,
        online_set.planning_result.model_copy(
            update={"source": DataSource.ONLINE_JISU}
        ),
    ).model_copy(update={"source": DataSource.ONLINE_JISU})


def selected_evaluation(env: TicketingEnv) -> OptionEvaluation:
    result = env.planning_result
    if result.recommendation is not None:
        for row in result.recommendation.recommended:
            if row.evaluation.option.option_id == env.option_id:
                return row.evaluation
    for evaluation in result.feasible:
        if evaluation.option.option_id == env.option_id:
            return evaluation
    raise AssertionError("未找到所选方案评估")


def create_conversation(database: Database, title: str = "票务测试会话") -> uuid.UUID:
    from app.conversation import service as conversation_service

    with database.session() as session:
        return conversation_service.create_conversation(session, title=title).id


def make_quote(
    env: TicketingEnv,
    *,
    now: datetime = NOW,
    passenger_ids=None,
    conversation_id: uuid.UUID | None = None,
):
    if conversation_id is None:
        conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        quote = prepare_booking(
            session,
            env.request(passenger_ids=passenger_ids),
            conversation_id=conversation_id,
            planning_sets=[env.result_set],
            now=now,
        )
    return quote, conversation_id


def inventory_remaining(database: Database, service_id: uuid.UUID, seat_type: str) -> int | None:
    with database.session() as session:
        return session.execute(
            text(
                "SELECT remaining FROM simulated_inventory "
                "WHERE service_id = :service_id AND seat_type = :seat_type"
            ),
            {"service_id": service_id.hex, "seat_type": seat_type},
        ).scalar_one()


def table_counts(database: Database) -> dict[str, int]:
    tables = ("orders", "tickets", "order_events", "pending_operations")
    with database.session() as session:
        return {
            table: int(session.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())
            for table in tables
        }
