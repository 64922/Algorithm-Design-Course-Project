"""把语义解析中的 REFERENCE 更新解析为展示集合中的稳定对象引用。"""

from __future__ import annotations

import re
from datetime import datetime

from app.conversation.display_refs import (
    DisplayCollection,
    DisplayReference,
    ReferenceResolution,
    resolve_display_reference,
)
from app.conversation.state_models import (
    ClarificationRequest,
    ReferenceBinding,
    SessionMemory,
    json_value,
    object_key_for,
)
from app.nlp.schemas import ParseResult, StateUpdate, UpdateTarget

_REFERENCE_KIND = {"outbound_option": "OUTBOUND", "return_option": "RETURN"}
_ORDINAL_RE = re.compile(r"第(?P<n>[一二两三四五六七八九十\d]+)(?P<unit>趟|班|条|套|个|项)")
_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _parse_cn_number(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if raw.startswith("十") and len(raw) == 2 and raw[1] in _CN_NUM:
        return 10 + _CN_NUM[raw[1]]
    if raw in _CN_NUM:
        return _CN_NUM[raw]
    return None


def implicit_ordinal_update(parse_result: ParseResult) -> StateUpdate | None:
    if any(item.op == "REFERENCE" for item in parse_result.state_updates):
        return None
    match = _ORDINAL_RE.search(parse_result.raw_text)
    if match is None:
        return None
    number = _parse_cn_number(match.group("n"))
    if number is None:
        return None
    return StateUpdate(
        op="REFERENCE",
        field="options_reference",
        value=str(number),
        raw_text=match.group(0),
        target=UpdateTarget(kind="PLAN"),
    )


def _kind_filter(field: str, collections: list[DisplayCollection]) -> str | None:
    desired = _REFERENCE_KIND.get(field)
    if desired is None:
        return None
    for collection in collections:
        if desired in collection.kind.upper() or any(
            desired in item.kind.upper() for item in collection.items
        ):
            return desired
    return None


def resolve_reference_update(
    update: StateUpdate,
    collections: list[DisplayCollection],
    session: SessionMemory,
    now: datetime,
) -> tuple[ReferenceBinding | None, ClarificationRequest | None]:
    raw_value = str(json_value(update.value)).strip()
    object_key = object_key_for(update.target)
    if update.field == "trip_reference":
        # 计划引用绝不绑定候选展示：无已绑定计划/焦点时先澄清，不写入猜测绑定。
        return None, ClarificationRequest(
            code="REFERENCE_NOT_FOUND",
            message="当前没有可引用的已绑定计划，请先选择或规划行程。",
            fields=[update.field],
        )
    if raw_value.upper() == "CURRENT":
        kind = _kind_filter(update.field, collections)
        current_resolution = resolve_display_reference(
            collections,
            position=1,
            kind=kind,
            active_collection_id=session.active_collection_id,
            now=now,
        )
        if (
            current_resolution.status != "RESOLVED"
            or current_resolution.reference is None
        ):
            code = (
                "REFERENCE_AMBIGUOUS"
                if current_resolution.status == "AMBIGUOUS" or not collections
                else "REFERENCE_NOT_FOUND"
            )
            return None, ClarificationRequest(
                code=code,
                message=current_resolution.message or "无法唯一确定当前候选展示。",
                fields=[update.field],
            )
        current_ref = current_resolution.reference
        binding = ReferenceBinding(
            field=update.field,
            object_key=object_key,
            collection_id=current_ref.collection_id,
            display_version=current_ref.display_version,
            position=current_ref.position,
            stable_id=current_ref.stable_id,
            kind=current_ref.kind,
            stale=current_resolution.stale,
            requires_revalidation=current_resolution.requires_revalidation,
            revalidation_tool=current_resolution.revalidation_tool,
        )
        return binding, None
    try:
        position = int(raw_value)
    except (TypeError, ValueError):
        return None, ClarificationRequest(
            code="REFERENCE_AMBIGUOUS",
            message="无法识别要引用的候选位置，请确认指代第几项。",
            fields=[update.field],
        )
    kind = _kind_filter(update.field, collections)
    resolution: ReferenceResolution = resolve_display_reference(
        collections,
        position=position,
        kind=kind,
        active_collection_id=session.active_collection_id,
        now=now,
    )
    if resolution.status != "RESOLVED" or resolution.reference is None:
        code = (
            "REFERENCE_AMBIGUOUS"
            if resolution.status == "AMBIGUOUS" or not collections
            else "REFERENCE_NOT_FOUND"
        )
        return None, ClarificationRequest(
            code=code,
            message=resolution.message or "无法唯一确定指代对象",
            fields=[update.field],
        )
    ref: DisplayReference = resolution.reference
    binding = ReferenceBinding(
        field=update.field,
        object_key=object_key,
        collection_id=ref.collection_id,
        display_version=ref.display_version,
        position=ref.position,
        stable_id=ref.stable_id,
        kind=ref.kind,
        stale=resolution.stale,
        requires_revalidation=resolution.requires_revalidation,
        revalidation_tool=resolution.revalidation_tool,
    )
    return binding, None


__all__ = ["implicit_ordinal_update", "resolve_reference_update"]
