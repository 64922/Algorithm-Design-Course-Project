"""候选展示集合、版本映射与稳定对象引用解析。

先按结果集 ID、展示版本、位置解析稳定对象 ID；重排生成新版本映射，旧引用不改指。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class DisplayItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1)
    stable_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(default="CANDIDATE", min_length=1, max_length=32)
    fields: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("stable_id", "kind")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("展示条目标识不能为空")
        return stripped


class DisplayCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: str = Field(min_length=1, max_length=128)
    display_version: int = Field(default=1, ge=1)
    kind: str = Field(default="CANDIDATE", min_length=1, max_length=32)
    source: str = Field(default="LOCAL_SIMULATED", min_length=1, max_length=32)
    queried_at: datetime | None = None
    expires_at: datetime | None = None
    stale: bool = False
    items: list[DisplayItem] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_mapping(self) -> DisplayCollection:
        positions = [item.position for item in self.items]
        if positions != list(range(1, len(self.items) + 1)):
            raise ValueError("展示集合位置必须从 1 开始连续有序")
        stable_ids = [item.stable_id for item in self.items]
        if len(set(stable_ids)) != len(stable_ids):
            raise ValueError("展示集合稳定对象 ID 不能重复")
        return self

    def position_to_stable_id(self) -> dict[int, str]:
        return {item.position: item.stable_id for item in self.items}

    def item_at(self, position: int) -> DisplayItem | None:
        for item in self.items:
            if item.position == position:
                return item
        return None


class DisplayReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection_id: str
    display_version: int = Field(ge=1)
    position: int = Field(ge=1)
    stable_id: str
    kind: str
    stale: bool = False
    requires_revalidation: bool = False


class ReferenceResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["RESOLVED", "AMBIGUOUS", "NOT_FOUND"]
    reference: DisplayReference | None = None
    item: DisplayItem | None = None
    stale: bool = False
    requires_revalidation: bool = False
    requires_clarification: bool = False
    revalidation_tool: str | None = None
    message: str = ""


def create_display_collection(
    result_set_id: str,
    items: list[DisplayItem],
    *,
    display_version: int = 1,
    kind: str = "CANDIDATE",
    source: str = "LOCAL_SIMULATED",
    queried_at: datetime | None = None,
    expires_at: datetime | None = None,
    stale: bool = False,
) -> DisplayCollection:
    normalized_id = result_set_id.strip()
    if not normalized_id:
        raise ValueError("结果集 ID 不能为空")
    return DisplayCollection(
        result_set_id=normalized_id,
        display_version=display_version,
        kind=kind,
        source=source,
        queried_at=queried_at,
        expires_at=expires_at,
        stale=stale,
        items=items,
    )


def reorder_display_collection(
    collection: DisplayCollection,
    ordered_stable_ids: list[str],
) -> DisplayCollection:
    """按新顺序生成递增版本映射；原版本保持不变，旧引用不随之改指。"""
    existing_ids = [item.stable_id for item in collection.items]
    if len(ordered_stable_ids) != len(existing_ids) or set(ordered_stable_ids) != set(
        existing_ids
    ):
        raise ValueError("重排必须包含原展示集合的全部稳定对象且不能重复")
    by_id = {item.stable_id: item for item in collection.items}
    new_items = [
        DisplayItem(
            position=index + 1,
            stable_id=stable_id,
            kind=by_id[stable_id].kind,
            fields=dict(by_id[stable_id].fields),
        )
        for index, stable_id in enumerate(ordered_stable_ids)
    ]
    return DisplayCollection(
        result_set_id=collection.result_set_id,
        display_version=collection.display_version + 1,
        kind=collection.kind,
        source=collection.source,
        queried_at=collection.queried_at,
        expires_at=collection.expires_at,
        stale=collection.stale,
        items=new_items,
    )


def collection_is_stale(
    collection: DisplayCollection, now: datetime | None
) -> bool:
    """展示集合是否过期：单一来源，供引用解析与上下文新鲜度判断复用。"""
    if collection.stale:
        return True
    if now is None or collection.expires_at is None:
        return False
    expires = collection.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    current = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return current > expires


def merge_display_collections(
    existing: list[DisplayCollection],
    incoming: list[DisplayCollection],
) -> tuple[list[DisplayCollection], str | None]:
    """合并新展示：同一结果集递增 display_version 并保留旧版本，活动集合指向最新展示。"""
    merged = list(existing)
    active: str | None = None
    for collection in incoming:
        versions = [
            item.display_version
            for item in merged
            if item.result_set_id == collection.result_set_id
        ]
        if versions:
            collection = collection.model_copy(
                update={"display_version": max(versions) + 1}
            )
        merged.append(collection)
        active = collection.result_set_id
    return merged, active


def _kind_matches(collection: DisplayCollection, kind: str | None) -> bool:
    if not kind:
        return True
    if collection.kind.strip().upper() == kind.upper():
        return True
    return any(item.kind.strip().upper() == kind.upper() for item in collection.items)


def resolve_display_reference(
    collections: list[DisplayCollection],
    *,
    position: int,
    collection_id: str | None = None,
    display_version: int | None = None,
    kind: str | None = None,
    active_collection_id: str | None = None,
    now: datetime | None = None,
) -> ReferenceResolution:
    pool = list(collections)
    if collection_id is not None:
        pool = [col for col in pool if col.result_set_id == collection_id]
    pool = [col for col in pool if _kind_matches(col, kind)]
    if display_version is not None:
        pool = [col for col in pool if col.display_version == display_version]

    if collection_id is None and display_version is None:
        if active_collection_id is not None:
            active = [col for col in pool if col.result_set_id == active_collection_id]
            if active:
                pool = active
        # 每个结果集只保留最新展示版本。
        latest: dict[str, DisplayCollection] = {}
        for col in pool:
            existing = latest.get(col.result_set_id)
            if existing is None or col.display_version > existing.display_version:
                latest[col.result_set_id] = col
        pool = list(latest.values())

    if collection_id is not None and display_version is None:
        versions: dict[int, DisplayCollection] = {
            col.display_version: col for col in pool
        }
        if versions:
            pool = [versions[max(versions)]]

    distinct_sets = {col.result_set_id for col in pool}
    if not pool:
        return ReferenceResolution(
            status="NOT_FOUND",
            requires_clarification=True,
            message="未找到对应的候选展示，请先查看候选列表后再指定第几项。",
        )
    if len(distinct_sets) > 1:
        return ReferenceResolution(
            status="AMBIGUOUS",
            requires_clarification=True,
            message="无法确定该指代对应哪一次候选展示，请确认指代哪组候选。",
        )
    collection = pool[0]
    found_item = collection.item_at(position)
    if found_item is None:
        return ReferenceResolution(
            status="NOT_FOUND",
            requires_clarification=True,
            message="展示集合中不存在该位置的候选，请确认要引用的候选项。",
        )
    stale = collection_is_stale(collection, now)
    reference = DisplayReference(
        collection_id=collection.result_set_id,
        display_version=collection.display_version,
        position=position,
        stable_id=found_item.stable_id,
        kind=found_item.kind,
        stale=stale,
        requires_revalidation=stale,
    )
    message = "引用已过期，需重新核验价格和余票" if stale else ""
    return ReferenceResolution(
        status="RESOLVED",
        reference=reference,
        item=found_item,
        stale=stale,
        requires_revalidation=stale,
        requires_clarification=False,
        revalidation_tool="check_availability" if stale else None,
        message=message,
    )


__all__ = [
    "DisplayCollection",
    "DisplayItem",
    "DisplayReference",
    "ReferenceResolution",
    "collection_is_stale",
    "create_display_collection",
    "merge_display_collections",
    "reorder_display_collection",
    "resolve_display_reference",
]
