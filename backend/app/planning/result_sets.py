"""结果集快照：持久化到 conversation_states.focus["planning_result_sets"]（无迁移）。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.time import to_utc
from app.planning.schemas import PlanningResult
from app.railway.enums import DataSource
from app.trips.schemas import TripPlan

RESULT_SET_TTL = timedelta(minutes=30)
MAX_RESULT_SETS = 3
ResultSetCollection = tuple["PlanningResultSet", ...]


class PlanningResultSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    plan_id: uuid.UUID
    revision: int = Field(ge=1)
    source: DataSource
    queried_at: datetime
    expires_at: datetime
    plan: TripPlan
    planning_result: PlanningResult

    @field_validator("queried_at", "expires_at", mode="after")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("时间必须包含时区信息")
        return to_utc(value)


def build_result_set(
    plan: TripPlan,
    planning_result: PlanningResult,
    result_set_id: uuid.UUID,
) -> PlanningResultSet:
    queried_at = to_utc(planning_result.queried_at)
    return PlanningResultSet(
        result_set_id=result_set_id,
        plan_id=plan.id,
        revision=plan.revision,
        source=planning_result.source,
        queried_at=queried_at,
        expires_at=queried_at + RESULT_SET_TTL,
        plan=plan,
        planning_result=planning_result,
    )


def parse_result_sets(raw: object) -> dict[str, PlanningResultSet]:
    """容错解析既有 focus 快照：损坏或键不一致的条目忽略，不伪造。"""
    if not isinstance(raw, Mapping):
        return {}
    parsed: dict[str, PlanningResultSet] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or value is None:
            continue
        try:
            if isinstance(value, PlanningResultSet):
                model = value
            elif isinstance(value, Mapping):
                model = PlanningResultSet.model_validate(dict(value))
            else:
                continue
        except (ValidationError, ValueError, TypeError):
            continue
        if str(model.result_set_id) != key:
            continue
        parsed[key] = model
    return parsed


def merge_result_sets(
    existing: object,
    new_sets: Sequence[PlanningResultSet | Mapping[str, Any]] = (),
) -> dict[str, dict[str, Any]]:
    """合并快照并仅保留最近 3 个（按查询时间，后加入者优先）。"""
    merged: list[tuple[int, PlanningResultSet]] = []
    sequence = 0
    for model in parse_result_sets(existing).values():
        merged.append((sequence, model))
        sequence += 1
    for item in new_sets:
        if isinstance(item, PlanningResultSet):
            model = item
        else:
            try:
                model = PlanningResultSet.model_validate(dict(item))
            except (ValidationError, ValueError, TypeError):
                continue
        merged = [
            pair for pair in merged if str(pair[1].result_set_id) != str(model.result_set_id)
        ]
        merged.append((sequence, model))
        sequence += 1
    merged.sort(key=lambda pair: (pair[1].queried_at, pair[0]))
    kept = merged[-MAX_RESULT_SETS:]
    return {
        str(model.result_set_id): model.model_dump(mode="json")
        for _, model in kept
    }


def result_set_collection(raw: object) -> ResultSetCollection:
    """把 focus JSON 或领域集合统一解析为不可变的结果集集合。"""
    if isinstance(raw, PlanningResultSet):
        return (raw,)
    if isinstance(raw, Mapping):
        return tuple(parse_result_sets(raw).values())
    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
        return ()
    by_id: dict[str, PlanningResultSet] = {}
    for item in raw:
        model: PlanningResultSet | None = None
        if isinstance(item, PlanningResultSet):
            model = item
        elif isinstance(item, Mapping):
            try:
                model = PlanningResultSet.model_validate(dict(item))
            except (ValidationError, ValueError, TypeError):
                continue
        if model is not None:
            by_id[str(model.result_set_id)] = model
    return tuple(by_id.values())


def combine_result_sets(*sources: object) -> ResultSetCollection:
    """合并多个来源的结果集；后出现者覆盖同 id 快照，返回不可变集合。"""
    merged: dict[str, PlanningResultSet] = {}
    for source in sources:
        for model in result_set_collection(source):
            merged[str(model.result_set_id)] = model
    return tuple(merged.values())


def find_result_set(
    planning_sets: object, result_set_id: uuid.UUID | str
) -> PlanningResultSet | None:
    target = str(result_set_id)
    for model in result_set_collection(planning_sets):
        if str(model.result_set_id) == target:
            return model
    return None


__all__ = [
    "MAX_RESULT_SETS",
    "PlanningResultSet",
    "RESULT_SET_TTL",
    "ResultSetCollection",
    "build_result_set",
    "combine_result_sets",
    "find_result_set",
    "merge_result_sets",
    "parse_result_sets",
    "result_set_collection",
]
