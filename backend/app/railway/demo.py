from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, format_config_error
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import SOURCE_LOCAL_SIMULATED, SeatType, ToolStatus
from app.railway.schemas import (
    CheckAvailabilityInput,
    GetTrainDetailsInput,
    ResolveStationInput,
    SearchTrainsInput,
)
from app.railway.seed import (
    DEFAULT_SEED_END_DATE,
    DEFAULT_SEED_START_DATE,
    SeedSummary,
    seed_simulated_railway,
)
from app.railway.service import RailwayQueryService

FIXED_DEMO_CLOCK = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)  # 北京时间 2026-12-20 10:00
DEMO_DEPARTURE_DATE = date(2026, 12, 25)
DEMO_ORIGIN = "武汉"
DEMO_DESTINATION = "上海"
DEMO_PASSENGER_COUNT = 2
DEMO_SEAT_TYPE = SeatType.SECOND_CLASS


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        normalized = value.replace(tzinfo=UTC)
    else:
        normalized = value.astimezone(UTC)
    return normalized.isoformat().replace("+00:00", "Z")


def _seed_summary_payload(summary: SeedSummary) -> dict[str, object]:
    return {
        "start_date": summary.start_date.isoformat(),
        "end_date": summary.end_date.isoformat(),
        "stations_inserted": summary.stations_inserted,
        "stations_existing": summary.stations_existing,
        "services_inserted": summary.services_inserted,
        "services_existing": summary.services_existing,
        "inventory_inserted": summary.inventory_inserted,
        "inventory_existing": summary.inventory_existing,
    }


def _status_payload(status: ToolStatus, data: dict[str, object]) -> dict[str, object]:
    return {"status": status.value, **data}


def _run_against_url(
    database_url: str,
    *,
    clock: datetime,
    departure_date: date,
    seed_start_date: date,
    seed_end_date: date,
) -> dict[str, object]:
    settings = Settings(_env_file=None, database_url=database_url)
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_summary = seed_simulated_railway(
                session,
                start_date=seed_start_date,
                end_date=seed_end_date,
            )

        service = RailwayQueryService(database, clock=lambda: clock)

        origin_result = service.resolve_station(ResolveStationInput(name=DEMO_ORIGIN))
        if origin_result.status is not ToolStatus.SUCCESS or origin_result.data is None:
            raise RuntimeError(f"演示失败：无法解析出发城市（{origin_result.status.value}）")
        destination_result = service.resolve_station(
            ResolveStationInput(name=DEMO_DESTINATION)
        )
        if destination_result.status is not ToolStatus.SUCCESS or destination_result.data is None:
            raise RuntimeError(f"演示失败：无法解析到达城市（{destination_result.status.value}）")

        search_result = service.search_trains(
            SearchTrainsInput(
                origin=DEMO_ORIGIN,
                destination=DEMO_DESTINATION,
                departure_date=departure_date,
                passenger_count=DEMO_PASSENGER_COUNT,
            )
        )
        if search_result.status is not ToolStatus.SUCCESS or search_result.data is None:
            raise RuntimeError(f"演示失败：查车未返回车次（{search_result.status.value}）")
        if not search_result.data.items:
            raise RuntimeError("演示失败：查车结果为空")
        selected_train = search_result.data.items[0]
        candidate_id = selected_train.candidate_id

        details_result = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate_id)
        )
        if details_result.status is not ToolStatus.SUCCESS or details_result.data is None:
            raise RuntimeError(f"演示失败：无法读取候选车次详情（{details_result.status.value}）")
        details_payload = _status_payload(
            details_result.status,
            details_result.data.model_dump(mode="json"),
        )
        stops = details_result.data.stops
        details_payload["stops_known"] = stops is not None
        details_payload["stop_count"] = len(stops) if stops is not None else 0

        availability_result = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_id,
                seat_type=DEMO_SEAT_TYPE,
                passenger_count=DEMO_PASSENGER_COUNT,
            )
        )
        if availability_result.status is not ToolStatus.SUCCESS or availability_result.data is None:
            raise RuntimeError(
                f"演示失败：无法复核候选席别余票（{availability_result.status.value}）"
            )
        availability_payload = _status_payload(
            availability_result.status,
            availability_result.data.model_dump(mode="json"),
        )

        search_data = search_result.data
        search_payload = _status_payload(
            search_result.status,
            {
                "departure_date": search_data.departure_date,
                "passenger_count": search_data.passenger_count,
                "train_count": len(search_data.items),
                "train_numbers": [train.train_number for train in search_data.items],
                "selected_candidate_id": str(candidate_id),
                "selected": selected_train.model_dump(mode="json"),
                "source": search_data.source.value,
                "queried_at": _iso_utc(search_data.queried_at),
            },
        )

        return {
            "source": SOURCE_LOCAL_SIMULATED.value,
            "queried_at": _iso_utc(clock),
            "seed": _seed_summary_payload(seed_summary),
            "resolve_origin": _status_payload(
                origin_result.status,
                origin_result.data.model_dump(mode="json"),
            ),
            "resolve_destination": _status_payload(
                destination_result.status,
                destination_result.data.model_dump(mode="json"),
            ),
            "search": search_payload,
            "selected_candidate_id": str(candidate_id),
            "train_details": details_payload,
            "availability": availability_payload,
        }
    finally:
        database.dispose()


def run_demo(
    *,
    database_url: str | None = None,
    clock: datetime = FIXED_DEMO_CLOCK,
    departure_date: date = DEMO_DEPARTURE_DATE,
    seed_start_date: date = DEFAULT_SEED_START_DATE,
    seed_end_date: date = DEFAULT_SEED_END_DATE,
) -> dict[str, object]:
    """运行离线演示链路；未指定数据库时在临时目录创建独立 SQLite。"""

    if database_url is not None:
        return _run_against_url(
            database_url,
            clock=clock,
            departure_date=departure_date,
            seed_start_date=seed_start_date,
            seed_end_date=seed_end_date,
        )
    with tempfile.TemporaryDirectory(prefix="railmind-railway-demo-") as temp_dir:
        db_path = Path(temp_dir) / "railmind-demo.db"
        return _run_against_url(
            f"sqlite:///{db_path.as_posix()}",
            clock=clock,
            departure_date=departure_date,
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
    parser = argparse.ArgumentParser(description="运行本地模拟铁路查询离线演示（不触网）")
    parser.add_argument(
        "--database-url",
        default=None,
        help="可选 SQLite 地址；省略时在临时目录创建独立数据库",
    )
    parser.add_argument(
        "--departure-date",
        type=_parse_date,
        default=DEMO_DEPARTURE_DATE,
        help="演示查询出发日期 YYYY-MM-DD（默认 2026-12-25）",
    )
    parser.add_argument(
        "--seed-start",
        "--seed-start-date",
        dest="seed_start_date",
        type=_parse_date,
        default=DEFAULT_SEED_START_DATE,
    )
    parser.add_argument(
        "--seed-end",
        "--seed-end-date",
        dest="seed_end_date",
        type=_parse_date,
        default=DEFAULT_SEED_END_DATE,
    )
    args = parser.parse_args(argv)
    try:
        report = run_demo(
            database_url=args.database_url,
            departure_date=args.departure_date,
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
