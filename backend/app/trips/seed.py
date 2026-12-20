"""五名模拟成人的幂等初始化与离线 CLI。

只预置模拟显示名与固定排序号，不采集真实证件或联系方式；重复运行只补充缺失位置，
绝不覆盖用户已修改的 display_name。
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, format_config_error
from app.database.session import Database
from app.trips.models import Passenger

PASSENGER_NAMES: tuple[str, ...] = ("本人", "小王", "小李", "小张", "小陈")
PASSENGER_SEED_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "railmind:passengers:v1")


@dataclass(frozen=True)
class PassengerSeedSummary:
    inserted: int
    existing: int


def passenger_id_for(position: int) -> uuid.UUID:
    return uuid.uuid5(PASSENGER_SEED_NAMESPACE, f"passenger:{position}")


def seed_passengers(session: Session) -> PassengerSeedSummary:
    existing_positions = set(session.scalars(select(Passenger.position)))
    inserted = 0
    existing = 0
    for position, display_name in enumerate(PASSENGER_NAMES, start=1):
        if position in existing_positions:
            existing += 1
            continue
        session.add(
            Passenger(
                id=passenger_id_for(position),
                display_name=display_name,
                position=position,
            )
        )
        inserted += 1
    session.flush()
    return PassengerSeedSummary(inserted=inserted, existing=existing)


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        try:
            with database.session() as session:
                summary = seed_passengers(session)
        except SQLAlchemyError:
            print(
                "模拟乘车人初始化失败：数据库不可用或尚未迁移，请先运行数据库迁移",
                file=sys.stderr,
            )
            return 1
    finally:
        database.dispose()

    print(
        "模拟乘车人初始化完成："
        f"新增 {summary.inserted}（已有 {summary.existing}），保留已有昵称"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
