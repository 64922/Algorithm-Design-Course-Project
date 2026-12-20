"""本地模拟铁路目录与确定性种子数据。

全部数据均为本地可控模拟数据，不调用在线铁路 API、不读取在线凭据，不代表实时余票或开行承诺。
静态目录与车次计划分别定义在 ``catalog`` 与 ``schedules``，本模块负责校验、确定性 ID 与幂等写入。
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import cast

from pydantic import ValidationError
from sqlalchemy import Table, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, format_config_error
from app.core.time import SHANGHAI_TZ, to_utc
from app.database.session import Database
from app.railway.catalog import (
    DEFAULT_SEED_END_DATE,
    DEFAULT_SEED_START_DATE,
    PLANNED_CITIES,
    SEED_NAMESPACE,
    STATION_NAMES,
    STATIONS,
    ScheduleDef,
)
from app.railway.enums import SeatType
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.railway.schedules import SCHEDULES
from app.railway.schemas import StoredStop, validate_stored_stops

__all__ = [
    "DEFAULT_SEED_END_DATE",
    "DEFAULT_SEED_START_DATE",
    "PLANNED_CITIES",
    "SeedSummary",
    "seed_simulated_railway",
]


@dataclass(frozen=True)
class SeedSummary:
    start_date: date
    end_date: date
    stations_inserted: int
    stations_existing: int
    services_inserted: int
    services_existing: int
    inventory_inserted: int
    inventory_existing: int


@dataclass(frozen=True)
class _PreparedSchedule:
    definition: ScheduleDef
    stops: list[dict[str, object]] | None


@lru_cache(maxsize=1)
def _prepared_schedules() -> tuple[_PreparedSchedule, ...]:
    prepared: list[_PreparedSchedule] = []
    for schedule in SCHEDULES:
        stops_dicts: list[dict[str, object]] | None = None
        if schedule.stops is not None:
            validated = validate_stored_stops(list(schedule.stops))
            _validate_stop_sequence(schedule, validated)
            stops_dicts = [stop.model_dump(mode="json") for stop in validated]
        prepared.append(_PreparedSchedule(definition=schedule, stops=stops_dicts))
    return tuple(prepared)


def _validate_stop_sequence(schedule: ScheduleDef, stops: list[StoredStop]) -> None:
    if len(stops) < 2:
        raise ValueError(f"{schedule.train_number} 经停信息至少需要始发与终到两站")
    first = stops[0]
    last = stops[-1]
    origin_name = STATION_NAMES[schedule.origin_code]
    destination_name = STATION_NAMES[schedule.destination_code]
    if first.station_name != origin_name or first.day_offset != 0:
        raise ValueError(f"{schedule.train_number} 经停首站与发站不一致")
    if first.departure_time != schedule.departure_time.strftime("%H:%M"):
        raise ValueError(f"{schedule.train_number} 经停首站出发时刻与车次不一致")
    if last.station_name != destination_name:
        raise ValueError(f"{schedule.train_number} 经停末站与到站不一致")
    if (
        last.arrival_time != schedule.arrival_time.strftime("%H:%M")
        or last.day_offset != schedule.arrival_day_offset
    ):
        raise ValueError(f"{schedule.train_number} 经停末站到达时刻与车次不一致")

    previous_departure: int | None = None
    for index, stop in enumerate(stops):
        arrival = _stop_minute(stop.day_offset, stop.arrival_time)
        departure = _stop_minute(stop.day_offset, stop.departure_time)
        if arrival is not None and departure is not None and arrival > departure:
            raise ValueError(f"{schedule.train_number} 第 {index + 1} 站到达晚于出发")
        if previous_departure is not None and arrival is not None and arrival < previous_departure:
            raise ValueError(f"{schedule.train_number} 第 {index + 1} 站时刻早于上一站出发")
        if departure is not None:
            previous_departure = departure
        elif arrival is not None:
            previous_departure = arrival


def _stop_minute(day_offset: int, value: str | None) -> int | None:
    if value is None:
        return None
    hours, minutes = value.split(":")
    return day_offset * 24 * 60 + int(hours) * 60 + int(minutes)



def station_id_for_code(station_code: str) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"station:{station_code}")


def service_id_for(
    train_number: str,
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
) -> uuid.UUID:
    return uuid.uuid5(
        SEED_NAMESPACE,
        f"service:{train_number}:{origin_code}:{destination_code}:{to_utc(departure_at).isoformat()}",
    )


def inventory_id_for(service_id: uuid.UUID, seat_type: SeatType) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"inventory:{service_id}:{seat_type.value}")



def _insert_chunks(
    session: Session,
    table: Table,
    rows: list[dict[str, object]],
    chunk_size: int = 1000,
) -> None:
    if not rows:
        return
    for start in range(0, len(rows), chunk_size):
        session.execute(table.insert(), rows[start : start + chunk_size])

def seed_simulated_railway(
    session: Session,
    *,
    start_date: date = DEFAULT_SEED_START_DATE,
    end_date: date = DEFAULT_SEED_END_DATE,
) -> SeedSummary:
    """确定性地写入缺失的模拟站点、车次实例与库存，不覆盖已有行。"""

    if start_date > end_date:
        raise ValueError("start_date 不能晚于 end_date")
    prepared = _prepared_schedules()

    existing_stations = list(session.scalars(select(Station)))
    station_ids_by_code: dict[str, uuid.UUID] = {
        station.station_code: station.id for station in existing_stations
    }
    station_rows: list[dict[str, object]] = []
    stations_existing = 0
    for station_code, name, city in STATIONS:
        if station_code in station_ids_by_code:
            stations_existing += 1
            continue
        station_uuid = station_id_for_code(station_code)
        station_ids_by_code[station_code] = station_uuid
        station_rows.append(
            {
                "id": station_uuid,
                "station_code": station_code,
                "name": name,
                "city": city,
            }
        )
    _insert_chunks(session, cast(Table, Station.__table__), station_rows)

    existing_service_rows = session.execute(
        select(
            SimulatedService.id,
            SimulatedService.train_number,
            SimulatedService.origin_station_id,
            SimulatedService.destination_station_id,
            SimulatedService.departure_at,
        )
    ).all()
    existing_services: dict[tuple[str, uuid.UUID, uuid.UUID, datetime], uuid.UUID] = {
        (
            row.train_number,
            row.origin_station_id,
            row.destination_station_id,
            to_utc(row.departure_at),
        ): row.id
        for row in existing_service_rows
    }

    service_rows: list[dict[str, object]] = []
    candidate_services: list[tuple[uuid.UUID, _PreparedSchedule]] = []
    services_inserted = 0
    services_existing = 0
    current_date = start_date
    while current_date <= end_date:
        for item in prepared:
            schedule = item.definition
            origin_id = station_ids_by_code[schedule.origin_code]
            destination_id = station_ids_by_code[schedule.destination_code]
            departure_local = datetime.combine(
                current_date, schedule.departure_time, tzinfo=SHANGHAI_TZ
            )
            arrival_local = datetime.combine(
                current_date + timedelta(days=schedule.arrival_day_offset),
                schedule.arrival_time,
                tzinfo=SHANGHAI_TZ,
            )
            departure_utc = departure_local.astimezone(UTC)
            arrival_utc = arrival_local.astimezone(UTC)
            if arrival_utc <= departure_utc:
                raise ValueError(f"{schedule.train_number} 到达时间必须晚于出发时间")
            natural_key = (
                schedule.train_number,
                origin_id,
                destination_id,
                departure_utc,
            )
            existing_id = existing_services.get(natural_key)
            if existing_id is not None:
                services_existing += 1
                candidate_services.append((existing_id, item))
                continue
            service_uuid = service_id_for(
                schedule.train_number,
                schedule.origin_code,
                schedule.destination_code,
                departure_utc,
            )
            existing_services[natural_key] = service_uuid
            service_rows.append(
                {
                    "id": service_uuid,
                    "train_number": schedule.train_number,
                    "origin_station_id": origin_id,
                    "destination_station_id": destination_id,
                    "departure_at": departure_utc,
                    "arrival_at": arrival_utc,
                    "stops": item.stops,
                }
            )
            candidate_services.append((service_uuid, item))
            services_inserted += 1
        current_date += timedelta(days=1)
    _insert_chunks(session, cast(Table, SimulatedService.__table__), service_rows)

    existing_inventory_rows = session.execute(
        select(SimulatedInventory.service_id, SimulatedInventory.seat_type)
    ).all()
    existing_inventory: set[tuple[uuid.UUID, str]] = {
        (row.service_id, row.seat_type) for row in existing_inventory_rows
    }
    inventory_rows: list[dict[str, object]] = []
    inventory_inserted = 0
    inventory_existing = 0
    for service_uuid, item in candidate_services:
        for seat in item.definition.inventory:
            inventory_key = (service_uuid, seat.seat_type.value)
            if inventory_key in existing_inventory:
                inventory_existing += 1
                continue
            existing_inventory.add(inventory_key)
            inventory_rows.append(
                {
                    "id": inventory_id_for(service_uuid, seat.seat_type),
                    "service_id": service_uuid,
                    "seat_type": seat.seat_type.value,
                    "capacity": seat.capacity,
                    "remaining": seat.remaining,
                    "price_fen": seat.price_fen,
                }
            )
            inventory_inserted += 1
    _insert_chunks(session, cast(Table, SimulatedInventory.__table__), inventory_rows)

    return SeedSummary(
        start_date=start_date,
        end_date=end_date,
        stations_inserted=len(station_rows),
        stations_existing=stations_existing,
        services_inserted=services_inserted,
        services_existing=services_existing,
        inventory_inserted=inventory_inserted,
        inventory_existing=inventory_existing,
    )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"日期必须是 YYYY-MM-DD：{value}") from error


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(description="初始化本地模拟铁路站点、车次与库存（幂等）")
    parser.add_argument(
        "--start-date",
        "--start",
        dest="start_date",
        type=_parse_date,
        default=DEFAULT_SEED_START_DATE,
        help="模拟车次开始业务日期 YYYY-MM-DD",
    )
    parser.add_argument(
        "--end-date",
        "--end",
        dest="end_date",
        type=_parse_date,
        default=DEFAULT_SEED_END_DATE,
        help="模拟车次结束业务日期 YYYY-MM-DD",
    )
    args = parser.parse_args(argv)
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        try:
            with database.session() as session:
                summary = seed_simulated_railway(
                    session,
                    start_date=args.start_date,
                    end_date=args.end_date,
                )
        except SQLAlchemyError:
            print(
                "模拟铁路数据初始化失败：数据库不可用或尚未迁移，请先运行数据库迁移",
                file=sys.stderr,
            )
            return 1
        except ValueError as error:
            print(f"模拟铁路数据初始化失败：{error}", file=sys.stderr)
            return 1
    finally:
        database.dispose()

    print(
        "模拟铁路数据初始化完成："
        f"{summary.start_date.isoformat()}～{summary.end_date.isoformat()}，"
        f"新增站点 {summary.stations_inserted}（已有 {summary.stations_existing}），"
        f"新增车次 {summary.services_inserted}（已有 {summary.services_existing}），"
        f"新增库存 {summary.inventory_inserted}（已有 {summary.inventory_existing}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
