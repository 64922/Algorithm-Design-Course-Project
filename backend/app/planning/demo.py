"""多人、多段行程与约束校验的离线固定样例演示。

默认在临时目录创建独立 SQLite，执行迁移并写入本地模拟铁路与五名模拟乘车人；
不读取在线凭据、不触网、使用固定时钟，输出可复现 JSON。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, format_config_error
from app.core.time import SHANGHAI_TZ, to_utc
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.planning.constraints import evaluate_option
from app.planning.conversion import leg_from_train
from app.planning.schemas import OptionSegment
from app.planning.service import PlanningService
from app.planning.transfer import StationTransferPolicy
from app.railway.catalog import STATIONS
from app.railway.enums import SOURCE_LOCAL_SIMULATED, LocationKind, SeatType
from app.railway.schemas import Train
from app.railway.seed import SeedSummary, seed_simulated_railway
from app.railway.service import RailwayQueryService
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.models import Passenger
from app.trips.schemas import (
    BudgetSpec,
    PlanLeg,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripDraft,
    TripPlan,
)
from app.trips.seed import PassengerSeedSummary, seed_passengers
from app.trips.service import create_trip

FIXED_DEMO_CLOCK = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
DEMO_DATE = date(2026, 12, 25)
DEMO_SEED_START_DATE = date(2026, 12, 20)
DEMO_SEED_END_DATE = date(2026, 12, 27)


def _iso_utc(value: datetime) -> str:
    return to_utc(value).isoformat().replace("+00:00", "Z")


def _day_window(value: date) -> tuple[datetime, datetime]:
    local_start = datetime.combine(value, time.min, tzinfo=SHANGHAI_TZ)
    return local_start.astimezone(UTC), (local_start + timedelta(days=1)).astimezone(UTC)


def _local_datetime(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=SHANGHAI_TZ).astimezone(UTC)


def _city(name: str) -> SegmentLocation:
    return SegmentLocation(kind=LocationKind.CITY, city=name)


def _station(code: str) -> SegmentLocation:
    station = next(item for item in STATIONS if item[0] == code)
    _code, name, city = station
    return SegmentLocation(
        kind=LocationKind.STATION,
        city=city,
        station_id=uuid5(uuid5(NAMESPACE_URL, "station"), code),
        station_code=code,
        station_name=name,
    )


def _location(value: str | SegmentLocation) -> SegmentLocation:
    return _city(value) if isinstance(value, str) else value


def _build_plan(
    database: Database,
    passenger_ids: Sequence[UUID],
    *,
    title: str,
    origin: str | SegmentLocation,
    destination: str | SegmentLocation,
    passenger_count: int,
    seat_types: list[SeatType],
    hard_budget: BudgetSpec | None = None,
    departure_after: datetime | None = None,
    direct_only: bool = False,
) -> TripPlan:
    segment = PlanSegment(
        position=1,
        origin=_location(origin),
        destination=_location(destination),
        constraints=SegmentConstraints(
            departure_date=DEMO_DATE,
            seat_types=seat_types,
            departure_after=departure_after,
            direct_only=direct_only,
        ),
        legs=[],
    )
    draft = TripDraft(
        title=title,
        trip_type=TripType.ONE_WAY,
        status=TripStatus.DRAFT,
        passenger_ids=list(passenger_ids[:passenger_count]),
        segments=[segment],
        hard_budget=hard_budget,
    )
    with database.session() as session:
        return create_trip(session, draft, now=FIXED_DEMO_CLOCK)


def _select_leg(
    railway: RailwayQueryService,
    *,
    origin: str,
    destination: str,
    day: date,
    train_number: str,
    seat_type: SeatType,
    position: int,
) -> PlanLeg:
    start, end = _day_window(day)
    trains: list[Train] = railway.find_trains_between(
        origin=origin,
        destination=destination,
        departure_from=start,
        departure_to=end,
        passenger_count=1,
    )
    train = next(item for item in trains if item.train_number == train_number)
    offer = next(item for item in train.seats if item.seat_type is seat_type)
    return leg_from_train(train, offer, position)


def _run_against_url(
    database_url: str,
    *,
    clock: datetime,
    seed_start_date: date,
    seed_end_date: date,
) -> dict[str, object]:
    settings = Settings(_env_file=None, database_url=database_url)
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            passenger_summary: PassengerSeedSummary = seed_passengers(session)
            railway_summary: SeedSummary = seed_simulated_railway(
                session,
                start_date=seed_start_date,
                end_date=seed_end_date,
            )
            passenger_ids = list(
                session.scalars(select(Passenger.id).order_by(Passenger.position))
            )

        policy = StationTransferPolicy()
        planning = PlanningService(
            database,
            clock=lambda: clock,
            transfer_policy=policy,
        )

        budget_plan = _build_plan(
            database,
            passenger_ids,
            title="预算与可行样例：两人武汉到上海",
            origin="武汉",
            destination="上海",
            passenger_count=2,
            seat_types=[SeatType.SECOND_CLASS],
            hard_budget=BudgetSpec(
                amount_fen=50000,
                scope=BudgetScope.TRIP_TOTAL,
                mode=BudgetMode.HARD,
            ),
        )
        budget_result = planning.plan_trip(budget_plan)

        availability_plan = _build_plan(
            database,
            passenger_ids,
            title="余票样例：三人武汉到上海",
            origin="武汉",
            destination="上海",
            passenger_count=3,
            seat_types=[SeatType.SECOND_CLASS],
        )
        availability_result = planning.plan_trip(availability_plan)

        unknown_plan = _build_plan(
            database,
            passenger_ids,
            title="待核实样例：商务座未知价格与余票",
            origin="武汉",
            destination="上海",
            passenger_count=1,
            seat_types=[SeatType.BUSINESS_CLASS],
        )
        unknown_result = planning.plan_trip(unknown_plan)

        mismatch_plan = _build_plan(
            database,
            passenger_ids,
            title="同城异站样例：汉口到达与武汉站出发",
            origin="北京",
            destination="上海",
            passenger_count=1,
            seat_types=[SeatType.SECOND_CLASS],
        )
        railway = RailwayQueryService(database, clock=lambda: clock)
        first_leg = _select_leg(
            railway,
            origin="北京",
            destination="HKN",
            day=DEMO_DATE,
            train_number="D901",
            seat_type=SeatType.SECOND_CLASS,
            position=1,
        )
        second_leg = _select_leg(
            railway,
            origin="WHN",
            destination="上海",
            day=date(2026, 12, 26),
            train_number="G1022",
            seat_type=SeatType.SECOND_CLASS,
            position=2,
        )
        mismatch_evaluation = evaluate_option(
            mismatch_plan,
            [OptionSegment(segment_position=1, legs=[first_leg, second_leg])],
            policy=policy,
        )

        location_plan = _build_plan(
            database,
            passenger_ids,
            title="站点不匹配样例：要求汉口出发但车次从武汉出发",
            origin=_station("HKN"),
            destination=_station("AOH"),
            passenger_count=1,
            seat_types=[SeatType.SECOND_CLASS],
        )
        location_leg = _select_leg(
            railway,
            origin="WHN",
            destination="AOH",
            day=DEMO_DATE,
            train_number="G1022",
            seat_type=SeatType.SECOND_CLASS,
            position=1,
        )
        location_evaluation = evaluate_option(
            location_plan,
            [OptionSegment(segment_position=1, legs=[location_leg])],
            policy=policy,
        )

        compare_plan = _build_plan(
            database,
            passenger_ids,
            title="换乘比较样例：北京到上海",
            origin="北京",
            destination="上海",
            passenger_count=1,
            seat_types=[SeatType.SECOND_CLASS],
        )
        compare_result = planning.plan_trip(compare_plan, compare_transfers=True)

        direct_only_plan = _build_plan(
            database,
            passenger_ids,
            title="仅直达样例：晚间北京到上海",
            origin="北京",
            destination="上海",
            passenger_count=1,
            seat_types=[SeatType.SECOND_CLASS],
            departure_after=_local_datetime(DEMO_DATE, 20, 0),
            direct_only=True,
        )
        direct_only_result = planning.plan_trip(direct_only_plan)

        return {
            "source": SOURCE_LOCAL_SIMULATED.value,
            "queried_at": _iso_utc(clock),
            "seed": {
                "start_date": railway_summary.start_date.isoformat(),
                "end_date": railway_summary.end_date.isoformat(),
                "passengers_inserted": passenger_summary.inserted,
                "passengers_existing": passenger_summary.existing,
                "stations_inserted": railway_summary.stations_inserted,
                "services_inserted": railway_summary.services_inserted,
                "inventory_inserted": railway_summary.inventory_inserted,
            },
            "scenarios": {
                "budget_and_feasible": budget_result.model_dump(mode="json"),
                "availability": availability_result.model_dump(mode="json"),
                "unknown_price_and_remaining": unknown_result.model_dump(mode="json"),
                "station_location_mismatch": {
                    "evaluation": location_evaluation.model_dump(mode="json")
                },
                "same_city_different_station": {
                    "evaluation": mismatch_evaluation.model_dump(mode="json")
                },
                "transfer_compare": compare_result.model_dump(mode="json"),
                "direct_only_uncovered": direct_only_result.model_dump(mode="json"),
            },
            "notes": [
                "全部数据来自 LOCAL_SIMULATED 本地模拟铁路与固定时钟，不触网、不读在线凭据。",
                "有限覆盖不宣称全网最优；未知价格/余票标记待核实，不冒充可行或判为无票。",
            ],
        }
    finally:
        database.dispose()


def run_demo(
    *,
    database_url: str | None = None,
    clock: datetime = FIXED_DEMO_CLOCK,
    seed_start_date: date = DEMO_SEED_START_DATE,
    seed_end_date: date = DEMO_SEED_END_DATE,
) -> dict[str, object]:
    if database_url is not None:
        return _run_against_url(
            database_url,
            clock=clock,
            seed_start_date=seed_start_date,
            seed_end_date=seed_end_date,
        )
    with tempfile.TemporaryDirectory(prefix="railmind-planning-demo-") as temp_dir:
        db_path = Path(temp_dir) / "railmind-demo.db"
        return _run_against_url(
            f"sqlite:///{db_path.as_posix()}",
            clock=clock,
            seed_start_date=seed_start_date,
            seed_end_date=seed_end_date,
        )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"日期必须是 YYYY-MM-DD：{value}") from error


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="运行行程规划约束校验离线演示（不触网）")
    parser.add_argument(
        "--database-url",
        default=None,
        help="可选 SQLite 地址；省略时在临时目录创建独立数据库",
    )
    parser.add_argument(
        "--seed-start",
        "--seed-start-date",
        dest="seed_start_date",
        type=_parse_date,
        default=DEMO_SEED_START_DATE,
    )
    parser.add_argument(
        "--seed-end",
        "--seed-end-date",
        dest="seed_end_date",
        type=_parse_date,
        default=DEMO_SEED_END_DATE,
    )
    args = parser.parse_args(argv)
    try:
        report = run_demo(
            database_url=args.database_url,
            seed_start_date=args.seed_start_date,
            seed_end_date=args.seed_end_date,
        )
    except ValidationError as error:
        print(f"离线演示失败：配置不合法：{format_config_error(error)}", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("离线演示失败：本地数据库不可用或尚未迁移", file=sys.stderr)
        return 1
    except (RuntimeError, ValueError) as error:
        print(f"离线演示失败：{error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
