"""校验通过的 DeepSeek 辅助字段与规则结果合并及冲突复核。"""

from __future__ import annotations

from app.nlp.assist import ValidatedAssist
from app.nlp.intent_rules import apply_confirmation_rules
from app.nlp.labels import BusinessIntent
from app.nlp.rule_helpers import RuleParse, compute_missing_fields, target_kind
from app.nlp.schemas import (
    AssistantInfo,
    Conflict,
    LocationValue,
    ObjectKind,
    StateUpdate,
    TimeWindowValue,
    UpdateTarget,
)

_TARGET_KIND_BY_FIELD: dict[str, ObjectKind] = {
    "target_passenger": "PASSENGER",
    "target_segment": "SEGMENT",
    "fee_action": "ORDER",
    "order_reference": "ORDER",
    "policy_topic": "GLOBAL",
    "trip_title": "PLAN",
    "outbound_option": "PLAN",
    "return_option": "PLAN",
    "options_reference": "PLAN",
    "trip_reference": "PLAN",
}


def _bound_target(field_name: str, op: str, kind: ObjectKind, passenger: str | None,
                  segment: str | None, existing: UpdateTarget) -> UpdateTarget:
    specific = _TARGET_KIND_BY_FIELD.get(field_name)
    if specific is None:
        specific = "PLAN" if op == "REFERENCE" else kind
    return UpdateTarget(
        kind=specific,
        reference=existing.reference,
        passenger=passenger,
        segment=segment,
    )


def merge_validated_assist(
    validated: ValidatedAssist,
    *,
    text: str,
    revision: int,
    rules: RuleParse,
    intents: list[BusinessIntent],
    updates: list[StateUpdate],
    conflicts: list[Conflict],
    missing: list[str],
    clarification: list[str],
) -> tuple[
    AssistantInfo,
    list[BusinessIntent],
    list[StateUpdate],
    list[Conflict],
    list[str],
    list[str],
]:
    merged_intents = list(intents)
    if rules.rule_confidence == "LOW" and validated.intents:
        merged_intents = list(dict.fromkeys(validated.intents))
    merged_intents, _invalidated = apply_confirmation_rules(
        text, merged_intents, fallback_invalidated=rules.confirmation_invalidated
    )
    base_target = UpdateTarget(kind=target_kind(merged_intents))
    merged_updates = list(updates)
    bound_updates: dict[str, TimeWindowValue] = {}
    bound_spans: dict[str, tuple[int, int]] = {}
    for item in validated.fields:
        if item.field in {
            "departure_after", "departure_before", "arrival_after", "arrival_before"
        }:
            direction = "departure" if item.field.startswith("departure") else "arrival"
            field_name = f"{direction}_time_window"
            existing_window = next(
                (
                    update.value
                    for update in merged_updates
                    if update.field == field_name
                    and isinstance(update.value, TimeWindowValue)
                ),
                None,
            )
            current = bound_updates.get(field_name, existing_window or TimeWindowValue())
            if item.field.endswith("_after"):
                current = current.model_copy(update={"after": str(item.value)})
            else:
                current = current.model_copy(update={"before": str(item.value)})
            bound_updates[field_name] = current
            start, end = bound_spans.get(field_name, (item.start, item.end))
            bound_spans[field_name] = (min(start, item.start), max(end, item.end))
            continue
        if not any(update.field == item.field for update in merged_updates):
            merged_updates.append(StateUpdate(
                op="SET",
                field=item.field,
                value=item.value,
                raw_text=item.raw_text,
                start=item.start,
                end=item.end,
                source="USER_EXPLICIT",
                target=base_target,
                revision=revision,
                proposed_by="ASSIST",
            ))
    for field_name, window in bound_updates.items():
        if window.after is not None and window.before is not None:
            if window.after > window.before:
                conflicts.append(Conflict(
                    code="TIME_WINDOW_CONFLICT",
                    message="出发或到达时间边界互相矛盾",
                    fields=[field_name],
                ))
        start, end = bound_spans[field_name]
        updated = False
        for index, update in enumerate(merged_updates):
            if update.field == field_name:
                merged_updates[index] = update.model_copy(
                    update={"value": window, "raw_text": text[start:end],
                            "start": start, "end": end, "proposed_by": "ASSIST"}
                )
                updated = True
                break
        if not updated:
            merged_updates.append(StateUpdate(
                op="SET",
                field=field_name,
                value=window,
                raw_text=text[start:end],
                start=start,
                end=end,
                source="USER_EXPLICIT",
                target=base_target,
                revision=revision,
                proposed_by="ASSIST",
            ))

    final_kind = target_kind(merged_intents)
    final_passenger = next(
        (str(item.value) for item in merged_updates if item.field == "target_passenger"),
        None,
    )
    final_segment = next(
        (str(item.value) for item in merged_updates if item.field == "target_segment"),
        None,
    )
    merged_updates = [
        update.model_copy(
            update={
                "target": _bound_target(
                    update.field,
                    update.op,
                    final_kind,
                    final_passenger,
                    final_segment,
                    update.target,
                )
            }
        )
        for update in merged_updates
    ]

    conflicts.extend(recheck_conflicts(merged_updates))
    deduped_conflicts: list[Conflict] = []
    seen_conflicts: set[tuple[str, tuple[str, ...]]] = set()
    for conflict in conflicts:
        key = (conflict.code, tuple(conflict.fields))
        if key not in seen_conflicts:
            seen_conflicts.add(key)
            deduped_conflicts.append(conflict)
    if deduped_conflicts:
        missing_out: list[str] = []
        clarification_out: list[str] = []
    else:
        field_names = {update.field for update in merged_updates}
        missing_out = compute_missing_fields(merged_intents, field_names, text)
        clarification_out = clarification
    return (
        AssistantInfo(
            status="APPLIED",
            applied_fields=[item.field for item in validated.fields],
        ),
        merged_intents,
        merged_updates,
        deduped_conflicts,
        missing_out,
        clarification_out,
    )


def recheck_conflicts(updates: list[StateUpdate]) -> list[Conflict]:
    conflicts: list[Conflict] = []
    by_field = {update.field: update.value for update in updates}
    origin = by_field.get("origin")
    destination = by_field.get("destination")
    if isinstance(origin, LocationValue) and isinstance(destination, LocationValue):
        same_station = (
            origin.station_code is not None
            and destination.station_code is not None
            and origin.station_code == destination.station_code
        )
        same_city = origin.city == destination.city and (
            origin.kind == "CITY" or destination.kind == "CITY"
        )
        if same_station or same_city:
            conflicts.append(Conflict(
                code="ORIGIN_DESTINATION_SAME",
                message="出发地与目的地不能相同",
                fields=["origin", "destination"],
            ))
    departure = by_field.get("departure_date")
    returning = by_field.get("return_date")
    if isinstance(departure, str) and isinstance(returning, str) and returning < departure:
        conflicts.append(Conflict(
            code="RETURN_BEFORE_DEPARTURE",
            message="返程日期不能早于去程日期",
            fields=["departure_date", "return_date"],
        ))
    count = by_field.get("passenger_count")
    if isinstance(count, int) and not isinstance(count, bool) and (count < 1 or count > 5):
        conflicts.append(Conflict(
            code="PASSENGER_COUNT_INVALID",
            message="乘车人数必须在 1 至 5 人之间",
            fields=["passenger_count"],
        ))
    return conflicts

__all__ = ["merge_validated_assist", "recheck_conflicts"]
