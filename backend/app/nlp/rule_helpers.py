"""业务语义规则共享结构：目标、日期角色、时段合并、必要字段与冲突校验。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.nlp.labels import BusinessIntent
from app.nlp.normalizers import DateMatch, TimeMatch, find_location_spans
from app.nlp.schemas import (
    Conflict,
    LocationValue,
    ObjectKind,
    RuleConfidence,
    StateUpdate,
    TimeWindowValue,
    UpdateTarget,
)

_POLICY_TOPIC_PATTERNS: tuple[tuple[str, str], ...] = (
    ("自行车", "BICYCLE"),
    ("折叠车", "BICYCLE"),
    ("宠物", "PET"),
    ("动物", "PET"),
    ("充电宝", "POWER_BANK"),
    ("电池", "BATTERY"),
    ("儿童", "CHILD_TICKET"),
    ("学生", "STUDENT_TICKET"),
    ("学生票", "STUDENT_TICKET"),
    ("学生优惠票", "STUDENT_TICKET"),
    ("毕业生", "STUDENT_TICKET"),
    ("新生", "STUDENT_TICKET"),
    ("退票费", "REFUND"),
    ("退票", "REFUND"),
    ("改签费", "CHANGE"),
    ("改签", "CHANGE"),
    ("报销", "INVOICE"),
    ("发票", "INVOICE"),
    ("行李", "BAGGAGE"),
    ("安检", "SECURITY"),
    ("违禁", "PROHIBITED"),
    ("迟到", "LATE"),
    ("误车", "MISSED_TRAIN"),
)

def find_policy_topic(text: str) -> tuple[str, str, int, int] | None:
    topic_found: tuple[str, str, int, int] | None = None
    for keyword, topic in _POLICY_TOPIC_PATTERNS:
        pos = text.find(keyword)
        if pos >= 0 and (topic_found is None or pos < topic_found[2]):
            topic_found = (topic, keyword, pos, pos + len(keyword))
    return topic_found


@dataclass
class RuleParse:
    intents: list[BusinessIntent]
    rule_confidence: RuleConfidence
    updates: list[StateUpdate] = field(default_factory=list)
    requested_attributes: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    clarification_fields: list[str] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    confirmation_invalidated: bool = False
    requires_user_confirmation: bool = False


def target_kind(intents: list[BusinessIntent]) -> ObjectKind:
    if any(
        item
        in (
            BusinessIntent.QUERY_ORDER,
            BusinessIntent.CHANGE_TICKET,
            BusinessIntent.REFUND_TICKET,
            BusinessIntent.ESTIMATE_FEE,
        )
        for item in intents
    ):
        return "ORDER"
    if any(
        item
        in (
            BusinessIntent.SEARCH_TRAIN,
            BusinessIntent.QUERY_TRAIN_DETAIL,
            BusinessIntent.PLAN_TRIP,
            BusinessIntent.MODIFY_TRIP,
            BusinessIntent.COMPARE_OPTIONS,
            BusinessIntent.RECOMMEND_OPTION,
            BusinessIntent.SAVE_TRIP,
            BusinessIntent.LOAD_TRIP,
            BusinessIntent.RENAME_TRIP,
            BusinessIntent.COPY_TRIP,
            BusinessIntent.DELETE_TRIP,
            BusinessIntent.BOOK_TICKET,
        )
        for item in intents
    ):
        return "PLAN"
    return "GLOBAL"


def date_role(text: str, match: DateMatch) -> str:
    clause_start = match.start
    while clause_start > 0 and text[clause_start - 1] not in "，,。；;！!？?\n":
        clause_start -= 1
    clause_end = match.end
    while clause_end < len(text) and text[clause_end] not in "，,。；;！!？?\n":
        clause_end += 1
    before = text[clause_start:match.start]
    after = text[match.end:clause_end]
    context = before + after
    if re.search(r"返程|回程|回来|返回|到达日期", context):
        return "RETURN"
    if re.search(r"去程|出发|启程|动身|前往|出发日期", context):
        return "DEPARTURE"
    return "UNKNOWN"


def assign_locations(
    text: str,
) -> tuple[LocationValue | None, LocationValue | None, list[tuple[int, int]]]:
    spans = find_location_spans(text)
    origin: LocationValue | None = None
    destination: LocationValue | None = None
    used: list[tuple[int, int]] = []
    if not spans:
        return None, None, used
    for index, span in enumerate(spans):
        prev_end = spans[index - 1].end if index > 0 else 0
        next_start = spans[index + 1].start if index + 1 < len(spans) else len(text)
        prefix = text[prev_end:span.start]
        suffix = text[span.end:next_start]
        has_from = "从" in prefix
        has_to_before = bool(re.search(r"到|去|往|至", prefix))
        has_from_after = bool(re.search(r"到|去|往|至", suffix))
        if has_from and origin is None:
            origin = span.value
        elif (has_to_before or index > 0) and not has_from and destination is None:
            destination = span.value
        elif has_from_after and origin is None:
            origin = span.value
        elif destination is None:
            destination = span.value
        else:
            used.append((span.start, span.end))
            continue
        used.append((span.start, span.end))
    return origin, destination, used


def merge_time_windows(
    text: str,
    times: list[TimeMatch],
    revision: int,
    base_target: UpdateTarget,
) -> tuple[list[StateUpdate], list[Conflict]]:
    updates: list[StateUpdate] = []
    conflicts: list[Conflict] = []
    windows = (
        ("DEPARTURE", "departure_time_window"),
        ("ARRIVAL", "arrival_time_window"),
    )
    for direction, field_name in windows:
        matches = [item for item in times if item.direction == direction]
        if not matches:
            continue
        after: str | None = None
        before: str | None = None
        period: str | None = None
        explicit_after = False
        explicit_before = False
        for item in matches:
            if item.period:
                period = item.period
            if item.after is not None:
                if after is None or item.kind in {"after", "exact"}:
                    after = item.after
                if item.kind in {"after", "exact"}:
                    explicit_after = explicit_after or item.kind == "after"
            if item.before is not None:
                if before is None or item.kind in {"before", "exact"}:
                    before = item.before
                if item.kind in {"before", "exact"}:
                    explicit_before = explicit_before or item.kind == "before"
        conflict = False
        if after is not None and before is not None:
            if after > before or (after == before and explicit_after and explicit_before):
                conflict = True
        if conflict:
            conflicts.append(Conflict(
                code="TIME_WINDOW_CONFLICT",
                message="出发或到达时间边界互相矛盾",
                fields=[field_name],
            ))
            continue
        start = min(item.start for item in matches)
        end = max(item.end for item in matches)
        updates.append(StateUpdate(
            op="SET",
            field=field_name,
            value=TimeWindowValue(after=after, before=before, period=period),
            raw_text=text[start:end],
            start=start,
            end=end,
            source="USER_EXPLICIT",
            target=base_target,
            revision=revision,
        ))
    return updates, conflicts


def compute_missing_fields(
    intents: list[BusinessIntent],
    field_names: set[str],
    text: str,
) -> list[str]:
    missing: list[str] = []

    def require(field_name: str) -> None:
        if field_name not in field_names and field_name not in missing:
            missing.append(field_name)

    for intent in intents:
        if intent in {
            BusinessIntent.SEARCH_TRAIN,
            BusinessIntent.PLAN_TRIP,
            BusinessIntent.BOOK_TICKET,
        }:
            for field_name in ("origin", "destination", "departure_date"):
                require(field_name)
        elif intent is BusinessIntent.QUERY_TRAIN_DETAIL:
            if "train_number" not in field_names and "options_reference" not in field_names:
                require("train_number")
        elif intent is BusinessIntent.MODIFY_TRIP:
            change_fields = {
                "origin", "destination", "departure_date", "return_date",
                "departure_time_window", "arrival_time_window", "seat_type",
                "seat_types", "train_type", "train_types", "passenger_count",
                "budget", "outbound_option", "return_option",
                "relative_time_shift",
            }
            if not (field_names & change_fields):
                require("change")
        elif intent in {BusinessIntent.COMPARE_OPTIONS, BusinessIntent.RECOMMEND_OPTION}:
            if not (
                field_names
                & {"outbound_option", "return_option", "options_reference", "compare_dates"}
            ):
                require("options_reference")
        elif intent is BusinessIntent.LOAD_TRIP:
            if "trip_reference" not in field_names:
                require("trip_reference")
        elif intent is BusinessIntent.RENAME_TRIP:
            if "trip_title" not in field_names:
                require("trip_title")
        elif intent in {BusinessIntent.CHANGE_TICKET, BusinessIntent.REFUND_TICKET}:
            if not (
                field_names
                & {
                    "target_passenger", "target_segment", "order_reference",
                    "trip_reference",
                }
            ) and not re.search(r"当前|这个|这张|刚才", text):
                require("ticket_reference")
        elif intent is BusinessIntent.ESTIMATE_FEE:
            if "fee_action" not in field_names:
                require("fee_action")
        elif intent is BusinessIntent.QUERY_POLICY:
            if "policy_topic" not in field_names:
                require("policy_topic")
        elif intent is BusinessIntent.QUERY_ORDER:
            if "详情" in text and "order_reference" not in field_names:
                require("order_reference")
    return missing

__all__ = [
    "RuleParse",
    "assign_locations",
    "compute_missing_fields",
    "date_role",
    "find_policy_topic",
    "merge_time_windows",
    "target_kind",
]
