"""规则驱动的第二层业务语义字段解析与冲突/缺失收敛。"""

from __future__ import annotations

import re
from datetime import datetime

from app.nlp.intent_rules import (
    _AMBIGUOUS_TARGET_RE,
    _CURRENT_OPTION_RE,
    _CURRENT_TRIP_RE,
    _ORDER_REF_RE,
    _ORDINAL_RE,
    _PASSENGER_RE,
    _TRIP_TITLE_RE,
    detect_intents,
    requires_user_confirmation,
)
from app.nlp.labels import BusinessIntent
from app.nlp.normalizers import (
    DateMatch,
    chinese_to_number,
    extract_budget,
    extract_dates,
    extract_passenger_counts,
    extract_times,
    find_location_spans,
    find_seat_types,
    find_train_number,
    find_train_types,
)
from app.nlp.rule_helpers import (
    RuleParse,
    assign_locations,
    compute_missing_fields,
    date_role,
    find_policy_topic,
    merge_time_windows,
    target_kind,
)
from app.nlp.schemas import (
    Conflict,
    StateUpdate,
    UpdateTarget,
)
from app.nlp.temporal import extract_relative_time_shift

_REQUEST_ATTR_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "FEE",
        r"手续费|扣多少|要扣多少|要多少钱|试算|退票费|改签费|"
        r"(?:退票|改签|退了|改了)[^，。；;]{0,6}多少钱",
    ),
    ("PRICE", r"票价|价格|多少钱|费用"),
    ("AVAILABILITY", r"余票|有没有票|有票吗|还有票"),
    ("DURATION", r"多久|多长时间|时长|几个小时|耗时"),
    ("ARRIVAL_TIME", r"几点到|到达时间|什么时候到|到站时间"),
    ("DEPARTURE_TIME", r"几点出发|出发时间|发车时间|几点走|几点发"),
    ("TRAIN", r"车次|哪些车|有哪些车|有什么车|几趟|有哪些"),
)


def parse_rules(
    text: str,
    *,
    session_time: datetime,
    revision: int,
) -> RuleParse:
    intents, confidence, confirmation_invalidated = detect_intents(text)
    relative_shift = extract_relative_time_shift(text)
    if relative_shift is not None:
        blocked = bool(set(intents) & {
            BusinessIntent.QUERY_POLICY, BusinessIntent.ESTIMATE_FEE,
            BusinessIntent.BOOK_TICKET, BusinessIntent.CHANGE_TICKET,
            BusinessIntent.REFUND_TICKET,
        })
        if blocked:
            relative_shift = None
        elif BusinessIntent.MODIFY_TRIP not in intents:
            intents = [i for i in intents if i is not BusinessIntent.GENERAL_CHAT]
            intents.append(BusinessIntent.MODIFY_TRIP)
    base_kind = target_kind(intents)
    updates: list[StateUpdate] = []
    conflicts: list[Conflict] = []
    clarification: list[str] = []
    requested_attributes: list[str] = []

    passenger_value: str | None = None
    passenger_match = _PASSENGER_RE.search(text)
    if passenger_match is not None:
        passenger_value = "本人" if passenger_match.group(0) == "我的" else passenger_match.group(0)
    segment_value: str | None = None
    segments: set[str] = set()
    if "去程" in text:
        segments.add("OUTBOUND")
    if re.search(r"返程|回程|回来", text):
        segments.add("RETURN")
    if len(segments) == 1:
        segment_value = next(iter(segments))

    base_target = UpdateTarget(
        kind=base_kind,
        reference=None,
        passenger=passenger_value,
        segment=segment_value,
    )

    # 位置
    origin, destination, location_spans = assign_locations(text)
    masked: list[tuple[int, int]] = list(location_spans)
    for span in find_location_spans(text):
        masked.append((span.start, span.end))
    if relative_shift is not None:
        masked.append((relative_shift.start, relative_shift.end))
        updates.append(StateUpdate(
            op="SET", field="relative_time_shift",
            value={"direction": relative_shift.direction, "minutes": relative_shift.minutes,
                   "target_segment": relative_shift.target_segment},
            raw_text=relative_shift.raw, start=relative_shift.start,
            end=relative_shift.end, target=base_target, revision=revision,
        ))
    if origin is not None:
        origin_span = next(
            (item for item in find_location_spans(text) if item.value == origin),
            None,
        )
        updates.append(StateUpdate(
            op="SET", field="origin", value=origin,
            raw_text=origin_span.text if origin_span else text,
            start=origin_span.start if origin_span else None,
            end=origin_span.end if origin_span else None,
            target=base_target, revision=revision,
        ))
    if destination is not None:
        destination_span = next(
            (item for item in reversed(find_location_spans(text)) if item.value == destination),
            None,
        )
        updates.append(StateUpdate(
            op="SET", field="destination", value=destination,
            raw_text=destination_span.text if destination_span else text,
            start=destination_span.start if destination_span else None,
            end=destination_span.end if destination_span else None,
            target=base_target, revision=revision,
        ))

    # 日期
    dates, date_issues = extract_dates(text, session_time)
    for issue in date_issues:
        conflicts.append(Conflict(code=issue.code, message=issue.message, fields=["date"]))
    for date_item in dates:
        masked.append((date_item.start, date_item.end))
    if dates:
        if BusinessIntent.COMPARE_OPTIONS in intents and len(dates) >= 2:
            start, end = dates[0].start, dates[-1].end
            updates.append(StateUpdate(
                op="SET", field="compare_dates",
                value=[item.value.isoformat() for item in dates],
                raw_text=text[start:end], start=start, end=end,
                target=base_target, revision=revision,
            ))
        else:
            assigned: dict[str, DateMatch] = {}
            roles = [date_role(text, item) for item in dates]
            if len(dates) == 1:
                role = roles[0] if roles[0] != "UNKNOWN" else "DEPARTURE"
                if re.search(r"返程|回程|回来|返回", text) and roles[0] == "UNKNOWN":
                    role = "RETURN"
                assigned[role] = dates[0]
            else:
                for item, role in zip(dates, roles, strict=True):
                    if role in {"DEPARTURE", "RETURN"} and role not in assigned:
                        assigned[role] = item
                for item in dates:
                    if item in assigned.values():
                        continue
                    for role in ("DEPARTURE", "RETURN"):
                        if role not in assigned:
                            assigned[role] = item
                            break
            for role_name, date_item in assigned.items():
                field_name = "departure_date" if role_name == "DEPARTURE" else "return_date"
                updates.append(StateUpdate(
                    op="SET", field=field_name, value=date_item.value.isoformat(),
                    raw_text=date_item.raw, start=date_item.start, end=date_item.end,
                    target=base_target, revision=revision,
                ))
                if date_item.is_past:
                    conflicts.append(Conflict(
                        code="DATE_IN_PAST",
                        message="日期早于会话当日，请确认出行日期",
                        fields=[field_name],
                    ))
            if "DEPARTURE" in assigned and "RETURN" in assigned:
                if assigned["RETURN"].value < assigned["DEPARTURE"].value:
                    conflicts.append(Conflict(
                        code="RETURN_BEFORE_DEPARTURE",
                        message="返程日期不能早于去程日期",
                        fields=["departure_date", "return_date"],
                    ))

    # 到发时段
    times = extract_times(text)
    for time_item in times:
        masked.append((time_item.start, time_item.end))
    time_updates, time_conflicts = merge_time_windows(text, times, revision, base_target)
    updates.extend(time_updates)
    conflicts.extend(time_conflicts)

    # 车型、席别、车次号
    seat_matches = find_seat_types(text)
    train_matches = find_train_types(text)
    train_number = find_train_number(text)
    for alias_item in seat_matches + train_matches:
        masked.append((alias_item.start, alias_item.end))
    if train_number is not None:
        masked.append((train_number.start, train_number.end))
        updates.append(StateUpdate(
            op="SET", field="train_number", value=train_number.value,
            raw_text=train_number.raw, start=train_number.start, end=train_number.end,
            target=base_target, revision=revision,
        ))
    if seat_matches:
        unique_seats = list(dict.fromkeys(item.value for item in seat_matches))
        start = min(item.start for item in seat_matches)
        end = max(item.end for item in seat_matches)
        field_name = "seat_type" if len(unique_seats) == 1 else "seat_types"
        value: str | list[str] = unique_seats[0] if len(unique_seats) == 1 else unique_seats
        updates.append(StateUpdate(
            op="SET", field=field_name, value=value,
            raw_text=text[start:end], start=start, end=end,
            target=base_target, revision=revision,
        ))
    if train_matches:
        unique_types = list(dict.fromkeys(item.value for item in train_matches))
        start = min(item.start for item in train_matches)
        end = max(item.end for item in train_matches)
        field_name = "train_type" if len(unique_types) == 1 else "train_types"
        train_value: str | list[str] = (
            unique_types[0] if len(unique_types) == 1 else unique_types
        )
        updates.append(StateUpdate(
            op="SET", field=field_name, value=train_value,
            raw_text=text[start:end], start=start, end=end,
            target=base_target, revision=revision,
        ))

    # 人数
    counts = extract_passenger_counts(text)
    for count_item in counts:
        masked.append((count_item.start, count_item.end))
    passenger_count: int | None = None
    if counts:
        distinct = list(dict.fromkeys(item.value for item in counts))
        if any(value < 1 or value > 5 for value in distinct):
            conflicts.append(Conflict(
                code="PASSENGER_COUNT_INVALID",
                message="乘车人数必须在 1 至 5 人之间",
                fields=["passenger_count"],
            ))
        elif len(distinct) > 1:
            conflicts.append(Conflict(
                code="PASSENGER_COUNT_CONFLICT",
                message="同一轮出现不一致的乘车人数",
                fields=["passenger_count"],
            ))
        else:
            passenger_count = distinct[0]
            first = counts[0]
            updates.append(StateUpdate(
                op="SET", field="passenger_count", value=passenger_count,
                raw_text=first.raw, start=first.start, end=first.end,
                target=base_target, revision=revision,
            ))

    # 引用与目标
    ordinal_matches = list(_ORDINAL_RE.finditer(text))
    for ordinal_match in ordinal_matches:
        masked.append((ordinal_match.start(), ordinal_match.end()))
        parsed = chinese_to_number(ordinal_match.group("n"))
        if parsed is None:
            continue
        ordinal = str(int(parsed))
        after = text[ordinal_match.end(): ordinal_match.end() + 4]
        if "返程" in after or "回程" in after:
            field_name = "return_option"
        elif "去程" in after:
            field_name = "outbound_option"
        elif ordinal_match.group("unit") in {"个", "项"} and re.search(
            r"计划|行程", after
        ):
            field_name = "trip_reference"
        else:
            field_name = "options_reference"
        updates.append(StateUpdate(
            op="REFERENCE", field=field_name, value=ordinal,
            raw_text=ordinal_match.group(0),
            start=ordinal_match.start(), end=ordinal_match.end(),
            target=UpdateTarget(kind="PLAN", reference=None,
                               passenger=passenger_value, segment=segment_value),
            revision=revision,
        ))
    if (
        any(
            item in intents
            for item in (BusinessIntent.COMPARE_OPTIONS, BusinessIntent.RECOMMEND_OPTION)
        )
        and not any(update.field == "options_reference" for update in updates)
    ):
        current = _CURRENT_OPTION_RE.search(text)
        if current is not None:
            updates.append(StateUpdate(
                op="REFERENCE", field="options_reference", value="CURRENT",
                raw_text=current.group(0), start=current.start(), end=current.end(),
                target=UpdateTarget(kind="PLAN"),
                revision=revision,
            ))
    current_trip = _CURRENT_TRIP_RE.search(text)
    if current_trip is not None and not any(
        update.field == "trip_reference" for update in updates
    ):
        updates.append(StateUpdate(
            op="REFERENCE", field="trip_reference", value="CURRENT",
            raw_text=current_trip.group(0), start=current_trip.start(), end=current_trip.end(),
            target=UpdateTarget(kind="PLAN"), revision=revision,
        ))

    if passenger_value is not None:
        updates.append(StateUpdate(
            op="SET", field="target_passenger", value=passenger_value,
            raw_text=passenger_match.group(0) if passenger_match else passenger_value,
            start=passenger_match.start() if passenger_match else None,
            end=passenger_match.end() if passenger_match else None,
            target=UpdateTarget(kind="PASSENGER", passenger=passenger_value,
                               segment=segment_value),
            revision=revision,
        ))
    if segment_value is not None:
        segment_match = re.search(r"返程|回程|回来", text)
        raw = "去程" if segment_value == "OUTBOUND" else (
            segment_match.group(0) if segment_match else "返程"
        )
        raw_start = text.find(raw) if raw in text else None
        updates.append(StateUpdate(
            op="SET", field="target_segment", value=segment_value,
            raw_text=raw, start=raw_start,
            end=(raw_start + len(raw)) if raw_start is not None else None,
            target=UpdateTarget(kind="SEGMENT", passenger=passenger_value,
                               segment=segment_value),
            revision=revision,
        ))

    # 政策主题、费用动作、标题、订单引用
    if BusinessIntent.QUERY_POLICY in intents:
        topic_found = find_policy_topic(text)
        if topic_found is not None:
            updates.append(StateUpdate(
                op="SET", field="policy_topic", value=topic_found[0],
                raw_text=topic_found[1], start=topic_found[2], end=topic_found[3],
                target=UpdateTarget(kind="GLOBAL"), revision=revision,
            ))
    if BusinessIntent.ESTIMATE_FEE in intents:
        action: tuple[str, str, int, int] | None = None
        for pattern, action_value in (
            (r"改签|改了|改", "CHANGE"),
            (r"退票|退款|退了|退", "REFUND"),
        ):
            fee_match = re.search(pattern, text)
            if fee_match is not None and (
                action is None or fee_match.start() < action[2]
            ):
                action = (
                    action_value, fee_match.group(0), fee_match.start(), fee_match.end()
                )
        if action is not None:
            updates.append(StateUpdate(
                op="SET", field="fee_action", value=action[0],
                raw_text=action[1], start=action[2], end=action[3],
                target=UpdateTarget(kind="ORDER", passenger=passenger_value,
                                   segment=segment_value),
                revision=revision,
            ))
    if BusinessIntent.RENAME_TRIP in intents:
        title = _TRIP_TITLE_RE.search(text)
        if title is not None:
            group_start, group_end = title.span("title")
            updates.append(StateUpdate(
                op="SET", field="trip_title", value=title.group("title"),
                raw_text=title.group("title"), start=group_start, end=group_end,
                target=UpdateTarget(kind="PLAN"), revision=revision,
            ))
    order_ref = _ORDER_REF_RE.search(text)
    if order_ref is not None:
        updates.append(StateUpdate(
            op="SET", field="order_reference", value=order_ref.group(1),
            raw_text=order_ref.group(0), start=order_ref.start(), end=order_ref.end(),
            target=UpdateTarget(kind="ORDER", reference=order_ref.group(1)),
            revision=revision,
        ))

    # 请求属性
    if intents and not (
        len(intents) == 1
        and intents[0] in {BusinessIntent.GENERAL_CHAT, BusinessIntent.OUT_OF_SCOPE}
    ):
        attr_hits: list[tuple[int, int, str]] = []
        for attr, pattern in _REQUEST_ATTR_PATTERNS:
            for attr_match in re.finditer(pattern, text):
                if attr == "PRICE" and BusinessIntent.ESTIMATE_FEE in intents:
                    continue
                if any(
                    attr_match.start() < end and attr_match.end() > start
                    for start, end, _ in attr_hits
                ):
                    continue
                attr_hits.append((attr_match.start(), attr_match.end(), attr))
        if attr_hits:
            attr_hits.sort()
            requested_attributes = list(dict.fromkeys(item[2] for item in attr_hits))
            start = attr_hits[0][0]
            end = max(item[1] for item in attr_hits)
            updates.append(StateUpdate(
                op="SET", field="requested_attributes", value=requested_attributes,
                raw_text=text[start:end], start=start, end=end,
                target=base_target, revision=revision,
            ))

    # 预算（先用已解析字段区间遮蔽，避免日期/时段/人数/席别被误当金额）
    budget = extract_budget(
        text, masked_spans=masked, passenger_count=passenger_count
    )
    if budget is not None:
        if budget.issue is not None:
            conflicts.append(Conflict(
                code=budget.issue.code, message=budget.issue.message,
                fields=["budget"],
            ))
        else:
            updates.append(StateUpdate(
                op="SET", field="budget", value=budget.value,
                raw_text=budget.raw, start=budget.start, end=budget.end,
                target=base_target, revision=revision,
            ))
            if budget.value.basis == "UNKNOWN":
                clarification.append("budget_basis")
            if budget.value.scope == "UNKNOWN":
                clarification.append("budget_scope")

    # 冲突检查：出发地与目的地相同
    if origin is not None and destination is not None:
        same_station = (
            origin.station_code is not None
            and destination.station_code is not None
            and origin.station_code == destination.station_code
        )
        same_city_level = origin.city == destination.city and (
            origin.kind == "CITY" or destination.kind == "CITY"
        )
        if same_station or same_city_level:
            conflicts.append(Conflict(
                code="ORIGIN_DESTINATION_SAME",
                message="出发地与目的地不能相同",
                fields=["origin", "destination"],
            ))
    ambiguous = _AMBIGUOUS_TARGET_RE.search(text)
    if ambiguous is not None and not re.search(r"计划|行程|订单|票|改签", text):
        conflicts.append(Conflict(
            code="TARGET_AMBIGUOUS",
            message="计划与订单均可能是修改目标，请先澄清要修改的对象",
            fields=["target_passenger", "target_segment"],
        ))

    # 缺失的阻塞字段
    field_names = {update.field for update in updates}
    missing = compute_missing_fields(intents, field_names, text)

    applied = not conflicts
    if not applied:
        updates = []
        missing = []
        clarification = []
    return RuleParse(
        intents=intents,
        rule_confidence=confidence,
        updates=updates,
        requested_attributes=requested_attributes,
        missing_fields=missing,
        clarification_fields=clarification,
        conflicts=conflicts,
        confirmation_invalidated=confirmation_invalidated,
        requires_user_confirmation=requires_user_confirmation(intents),
    )

__all__ = [
    "RuleParse",
    "compute_missing_fields",
    "find_policy_topic",
    "parse_rules",
]
