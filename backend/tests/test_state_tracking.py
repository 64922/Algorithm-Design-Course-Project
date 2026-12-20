from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.conversation.display_refs import (
    DisplayItem,
    create_display_collection,
    reorder_display_collection,
    resolve_display_reference,
)
from app.conversation.state_tracker import (
    PendingOperation,
    SessionMemory,
    WorkingMemory,
    evolve_conversation_state,
    parse_session_memory,
    parse_working_memory,
)
from app.nlp.labels import BusinessIntent
from app.nlp.schemas import (
    LocalModelInfo,
    ParseResult,
    StateUpdate,
    SupervisorPrediction,
    UpdateTarget,
)

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _collection(
    *,
    result_set_id: str = "result-1",
    version: int = 1,
    kind: str = "CANDIDATE",
    expires_at: datetime | None = None,
    stale: bool = False,
    items: list[tuple[str, dict[str, Any]]] | None = None,
):
    raw_items = items or [
        ("C1", {"train_number": "G1001", "arrival_at": "2026-12-21T09:00:00+08:00"}),
        ("C2", {"train_number": "G1003", "arrival_at": "2026-12-21T10:30:00+08:00"}),
        ("C3", {"train_number": "G1005", "arrival_at": "2026-12-21T12:00:00+08:00"}),
    ]
    return create_display_collection(
        result_set_id,
        [
            DisplayItem(position=index + 1, stable_id=stable_id, kind=kind, fields=fields)
            for index, (stable_id, fields) in enumerate(raw_items)
        ],
        display_version=version,
        queried_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
        expires_at=expires_at,
        stale=stale,
    )


def _parse(
    text: str,
    updates: list[StateUpdate] | None = None,
    *,
    intents: tuple[str, ...] = ("PLAN_TRIP",),
    requested_attributes: list[str] | None = None,
    missing: list[str] | None = None,
    applied: bool = True,
) -> ParseResult:
    updates = list(updates or [])
    return ParseResult(
        raw_text=text,
        session_time="2026-12-20T10:00:00+08:00",
        business_intents=[BusinessIntent(item) for item in intents],
        requested_attributes=list(requested_attributes or []),
        supervisor=SupervisorPrediction(),
        local_model=LocalModelInfo(status="OK"),
        normalized_fields=list(updates),
        state_updates=list(updates),
        missing_fields=list(missing or []),
        next_question_fields=[missing[0]] if missing else [],
        applied=applied,
    )


def _update(
    field: str,
    value: Any,
    *,
    op: str = "SET",
    kind: str = "PLAN",
    passenger: str | None = None,
    segment: str | None = None,
    reference: str | None = None,
    source: str = "USER_EXPLICIT",
) -> StateUpdate:
    return StateUpdate(
        op=op,  # type: ignore[arg-type]
        field=field,
        value=value,
        raw_text=str(value),
        source=source,  # type: ignore[arg-type]
        target=UpdateTarget(
            kind=kind,  # type: ignore[arg-type]
            passenger=passenger,
            segment=segment,
            reference=reference,
        ),
    )


def _focus_with_collections(*collections: Any, active: str | None = None) -> dict[str, Any]:
    memory = SessionMemory(
        display_collections=list(collections),
        active_collection_id=active,
    )
    return {"session_memory": memory.model_dump(mode="json")}


def test_display_reference_resolves_version_position_stable_id_and_reorder_keeps_old() -> None:
    version1 = _collection(version=1)
    assert [item.position for item in version1.items] == [1, 2, 3]
    assert version1.position_to_stable_id() == {1: "C1", 2: "C2", 3: "C3"}

    resolved = resolve_display_reference(
        [version1], position=2, collection_id="result-1", now=NOW
    )
    assert resolved.status == "RESOLVED"
    assert resolved.reference is not None
    assert resolved.reference.stable_id == "C2"
    assert resolved.reference.display_version == 1
    assert resolved.reference.position == 2
    assert resolved.item is not None and resolved.item.fields["train_number"] == "G1003"

    version2 = reorder_display_collection(version1, ["C3", "C2", "C1"])
    assert version2.display_version == 2
    assert version1.position_to_stable_id() == {1: "C1", 2: "C2", 3: "C3"}
    assert version2.position_to_stable_id() == {1: "C3", 2: "C2", 3: "C1"}

    latest = resolve_display_reference(
        [version1, version2], position=1, collection_id="result-1", now=NOW
    )
    assert latest.reference is not None and latest.reference.stable_id == "C3"
    assert latest.reference.display_version == 2

    old = resolve_display_reference(
        [version1, version2],
        position=2,
        collection_id="result-1",
        display_version=1,
        now=NOW,
    )
    assert old.reference is not None
    assert old.reference.stable_id == "C2"
    assert old.reference.display_version == 1


def test_display_reference_ambiguity_and_expiry_require_clarification_or_revalidation() -> None:
    first = _collection(result_set_id="set-a", version=1)
    second = _collection(result_set_id="set-b", version=1)
    ambiguous = resolve_display_reference([first, second], position=2, now=NOW)
    assert ambiguous.status == "AMBIGUOUS"
    assert ambiguous.reference is None
    assert ambiguous.requires_clarification is True

    expired = _collection(
        result_set_id="set-expired",
        version=1,
        expires_at=NOW - timedelta(minutes=1),
    )
    stale = resolve_display_reference([expired], position=2, now=NOW)
    assert stale.status == "RESOLVED"
    assert stale.reference is not None and stale.reference.stable_id == "C2"
    assert stale.stale is True
    assert stale.requires_revalidation is True
    assert stale.item is not None and stale.revalidation_tool == "check_availability"

    missing = resolve_display_reference([first], position=9, now=NOW)
    assert missing.status == "NOT_FOUND"
    assert missing.requires_clarification is True


def test_second_train_reference_resolves_from_display_collection_and_exposes_arrival() -> None:
    focus = _focus_with_collections(_collection(), active="result-1")
    parsed = _parse(
        "第二趟几点到", intents=("SEARCH_TRAIN",), requested_attributes=["ARRIVAL_TIME"]
    )
    evolution = evolve_conversation_state(
        focus=focus,
        slots={},
        summary=None,
        result_refs=[],
        parse_result=parsed,
        now=NOW,
    )
    outcome = evolution.outcome
    assert outcome.clarifications == []
    assert len(outcome.resolved_references) == 1
    binding = outcome.resolved_references[0]
    assert binding.field == "options_reference"
    assert binding.stable_id == "C2"
    assert binding.display_version == 1
    assert binding.stale is False
    working = parse_working_memory(evolution.focus)
    assert working.slots["PLAN"]["options_reference"].value == "C2"
    assert working.reference_bindings[-1].stable_id == "C2"

    ambiguous = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=parsed, now=NOW,
    )
    assert ambiguous.outcome.clarifications
    assert ambiguous.outcome.clarifications[0].code == "REFERENCE_AMBIGUOUS"
    assert ambiguous.outcome.resolved_references == []


def test_expired_candidate_reference_marks_revalidation_required() -> None:
    expired = _collection(
        expires_at=NOW - timedelta(seconds=1),
    )
    focus = _focus_with_collections(expired, active="result-1")
    parsed = _parse("第二趟几点到", intents=("SEARCH_TRAIN",))
    evolution = evolve_conversation_state(
        focus=focus, slots={}, summary=None, result_refs=[],
        parse_result=parsed, now=NOW,
    )
    outcome = evolution.outcome
    assert len(outcome.stale_references) == 1
    assert outcome.stale_references[0].stable_id == "C2"
    assert outcome.stale_references[0].requires_revalidation is True
    assert outcome.revalidation_required is True
    working = parse_working_memory(evolution.focus)
    assert working.revalidation_required
    assert working.revalidation_required[0].stable_id == "C2"


def test_set_add_remove_keep_and_reference_operate_per_object_and_field() -> None:
    focus = _focus_with_collections(_collection(), active="result-1")
    parsed = _parse(
        "设置偏好",
        updates=[
            _update("origin", "武汉"),
            _update("preferred_seat", ["二等座"], kind="PLAN"),
            _update("preferred_seat", ["一等座"], op="ADD"),
            _update("preferred_seat", ["二等座"], op="REMOVE"),
            _update("destination", "上海", op="KEEP"),
            _update("outbound_option", "2", op="REFERENCE"),
        ],
        intents=("SEARCH_TRAIN",),
    )
    evolution = evolve_conversation_state(
        focus=focus, slots={}, summary=None, result_refs=[],
        parse_result=parsed, now=NOW,
    )
    working = parse_working_memory(evolution.focus)
    assert working.slots["PLAN"]["origin"].value == "武汉"
    assert working.slots["PLAN"]["preferred_seat"].value == ["一等座"]
    assert "destination" not in working.slots["PLAN"]
    assert working.slots["PLAN"]["outbound_option"].value == "C2"
    ops = {(item.op, item.field) for item in evolution.outcome.applied}
    assert ("SET", "origin") in ops
    assert ("ADD", "preferred_seat") in ops
    assert ("REMOVE", "preferred_seat") in ops
    assert ("KEEP", "destination") in ops
    assert ("REFERENCE", "outbound_option") in ops


def test_same_turn_conflicting_set_requires_clarification_without_writing() -> None:
    parsed = _parse(
        "改去上海还是北京",
        updates=[
            _update("destination", "上海"),
            _update("destination", "北京"),
        ],
        intents=("MODIFY_TRIP",),
    )
    evolution = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=parsed, now=NOW,
    )
    assert any(item.code == "UPDATE_CONFLICT" for item in evolution.outcome.clarifications)
    working = parse_working_memory(evolution.focus)
    assert "destination" not in working.slots.get("PLAN", {})


def test_priority_explicit_over_plan_over_requirement_over_default_and_summary() -> None:
    turn1 = evolve_conversation_state(
        focus={}, slots={}, summary="摘要说出发地是广州", result_refs=[],
        parse_result=_parse(
            "从武汉出发",
            updates=[_update("origin", "武汉"), _update("seat_type", "FIRST_CLASS")],
            intents=("PLAN_TRIP",),
        ),
        now=NOW,
    )
    assert parse_working_memory(turn1.focus).slots["PLAN"]["origin"].value == "武汉"

    # 下一轮：确认计划覆盖旧的会话要求，但不能覆盖旧要求的同层字段。
    turn2 = evolve_conversation_state(
        focus=turn1.focus, slots=turn1.slots, summary=turn1.summary, result_refs=[],
        parse_result=_parse("继续", intents=("PLAN_TRIP",)),
        confirmed_plan={"origin": "北京"},
        explicit_defaults={"seat_type": "SECOND_CLASS", "passenger_count": 1},
        summary_facts={"origin": "广州"},
        now=NOW,
    )
    working2 = parse_working_memory(turn2.focus)
    assert working2.slots["PLAN"]["origin"].value == "北京"
    assert working2.slots["PLAN"]["origin"].source == "CONFIRMED_PLAN"
    # 旧会话要求 seat_type 优先于本轮明示默认值。
    assert working2.slots["PLAN"]["seat_type"].value == "FIRST_CLASS"
    assert working2.slots["PLAN"]["passenger_count"].value == 1
    assert working2.slots["PLAN"]["passenger_count"].source == "EXPLICIT_DEFAULT"

    # 本轮明示优先于确认计划与摘要。
    turn3 = evolve_conversation_state(
        focus=turn2.focus, slots=turn2.slots, summary=turn2.summary, result_refs=[],
        parse_result=_parse(
            "改从上海出发",
            updates=[_update("origin", "上海")],
            intents=("MODIFY_TRIP",),
        ),
        confirmed_plan={"origin": "北京"},
        summary_facts={"origin": "广州"},
        now=NOW,
    )
    working3 = parse_working_memory(turn3.focus)
    assert working3.slots["PLAN"]["origin"].value == "上海"
    assert working3.slots["PLAN"]["origin"].source == "USER_EXPLICIT"


def test_summary_cannot_override_existing_fact() -> None:
    turn1 = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=_parse(
            "从武汉出发",
            updates=[_update("origin", "武汉")],
            intents=("PLAN_TRIP",),
        ),
        now=NOW,
    )
    turn2 = evolve_conversation_state(
        focus=turn1.focus, slots=turn1.slots, summary="摘要误写为北京", result_refs=[],
        parse_result=_parse("继续规划", intents=("PLAN_TRIP",)),
        summary_facts={"origin": "北京"},
        now=NOW,
    )
    working = parse_working_memory(turn2.focus)
    assert working.slots["PLAN"]["origin"].value == "武汉"


def test_consultation_keeps_focus_and_combined_merges_only_explicit_change() -> None:
    baseline = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=_parse(
            "明天从武汉到上海",
            updates=[
                _update("origin", "武汉"),
                _update("destination", "上海"),
                _update("departure_date", "2026-12-21"),
            ],
            intents=("SEARCH_TRAIN",),
            missing=("passenger_count",),
        ),
        now=NOW,
    )
    before_focus = parse_working_memory(baseline.focus)
    before_turn = before_focus.turn

    policy = evolve_conversation_state(
        focus=baseline.focus, slots=baseline.slots, summary=None, result_refs=[],
        parse_result=_parse(
            "充电宝能带吗",
            updates=[_update("policy_topic", "POWER_BANK", kind="GLOBAL")],
            intents=("QUERY_POLICY",),
        ),
        now=NOW,
    )
    assert policy.outcome.consultation_only is True
    after_policy = parse_working_memory(policy.focus)
    assert after_policy.turn == before_turn
    assert after_policy.slots == before_focus.slots
    assert after_policy.active_focus == before_focus.active_focus
    assert after_policy.missing_fields == before_focus.missing_fields
    assert "policy_topic" not in after_policy.slots.get("GLOBAL", {})

    combined = evolve_conversation_state(
        focus=policy.focus, slots=policy.slots, summary=None, result_refs=[],
        parse_result=_parse(
            "把返程改到周一，顺便问一下退票规定",
            updates=[
                _update("return_date", "2026-12-28", segment="RETURN"),
                _update("policy_topic", "REFUND", kind="GLOBAL"),
            ],
            intents=("MODIFY_TRIP", "QUERY_POLICY"),
        ),
        now=NOW,
    )
    working = parse_working_memory(combined.focus)
    assert working.slots["PLAN|segment=RETURN"]["return_date"].value == "2026-12-28"
    assert "policy_topic" not in working.slots.get("GLOBAL", {})
    # 未修改的原去过字段保持不变。
    assert working.slots["PLAN"]["origin"].value == "武汉"


def test_multi_passenger_multi_segment_updates_do_not_flatten_into_one_slot() -> None:
    parsed = _parse(
        "小王返程改到周一，小李返程改到周二，小王去程改到周五",
        updates=[
            _update("return_date", "2026-12-28", passenger="小王", segment="RETURN"),
            _update("return_date", "2026-12-29", passenger="小李", segment="RETURN"),
            _update("departure_date", "2026-12-25", passenger="小王", segment="OUTBOUND"),
        ],
        intents=("MODIFY_TRIP",),
    )
    evolution = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=parsed, now=NOW,
    )
    working = parse_working_memory(evolution.focus)
    assert working.slots["PLAN|passenger=小王|segment=RETURN"]["return_date"].value == "2026-12-28"
    assert working.slots["PLAN|passenger=小李|segment=RETURN"]["return_date"].value == "2026-12-29"
    outbound = working.slots["PLAN|passenger=小王|segment=OUTBOUND"]
    assert outbound["departure_date"].value == "2026-12-25"
    # 多对象修改不覆盖成一个扁平槽位。
    assert evolution.slots == {}

    follow = evolve_conversation_state(
        focus=evolution.focus, slots=evolution.slots, summary=None, result_refs=[],
        parse_result=_parse(
            "小王的返程改到周三",
            updates=[_update("return_date", "2026-12-30", passenger="小王", segment="RETURN")],
            intents=("MODIFY_TRIP",),
        ),
        now=NOW,
    )
    working2 = parse_working_memory(follow.focus)
    assert working2.slots["PLAN|passenger=小王|segment=RETURN"]["return_date"].value == "2026-12-30"
    assert working2.slots["PLAN|passenger=小李|segment=RETURN"]["return_date"].value == "2026-12-29"


def test_short_answer_fills_missing_slots_and_new_conversation_is_isolated() -> None:
    first = evolve_conversation_state(
        focus={}, slots={}, summary=None, result_refs=[],
        parse_result=_parse(
            "二等座多少钱",
            updates=[_update("seat_type", "SECOND_CLASS")],
            intents=("SEARCH_TRAIN",),
            requested_attributes=["PRICE"],
            missing=["origin", "destination", "departure_date"],
        ),
        now=NOW,
    )
    # 单纯属性问询不污染计划焦点，但保留待补信息由后续短答自然补齐。
    assert first.slots == {}

    second = evolve_conversation_state(
        focus=first.focus, slots=first.slots, summary=None, result_refs=[],
        parse_result=_parse(
            "武汉",
            updates=[_update("origin", "武汉")],
            intents=("SEARCH_TRAIN",),
            missing=["destination", "departure_date"],
        ),
        now=NOW,
    )
    working = parse_working_memory(second.focus)
    assert working.slots["PLAN"]["origin"].value == "武汉"
    assert working.missing_fields == ["destination", "departure_date"]
    assert second.slots["origin"] == "武汉"

    fresh = parse_working_memory({})
    assert fresh.slots == {}
    assert fresh.active_focus == {}
    assert fresh.missing_fields == []
    assert fresh.pending_operation is None
    assert parse_session_memory({}).display_collections == []


def test_pending_operation_is_not_confirmed_or_replayed_by_resume_confirm_or_cancel() -> None:
    pending = PendingOperation(
        operation_id="op-1",
        operation_type="BOOK_TICKET",
        status="PENDING",
        targets=[{"passenger": "本人", "segment": "OUTBOUND"}],
        quote={"amount_fen": 12300},
        expected_revision=2,
        expires_at="2026-12-20T10:10:00+00:00",
    )
    working = WorkingMemory(pending_operation=pending, turn=1)
    focus = {"working_memory": working.model_dump(mode="json")}

    for text, intent in (
        ("确认，就按这个办", "CONFIRM"),
        ("继续刚才的办理", "RESUME_TASK"),
        ("等等", "CANCEL"),
    ):
        evolution = evolve_conversation_state(
            focus=focus, slots={}, summary=None, result_refs=[],
            parse_result=_parse(text, intents=(intent,)),
            now=NOW,
        )
        result = parse_working_memory(evolution.focus)
        assert result.pending_operation is not None
        assert result.pending_operation.confirmed is False
        assert evolution.outcome.write_replay_triggered is False
        if intent == "CANCEL":
            assert result.pending_operation.status == "PAUSED"
            focus = evolution.focus
        else:
            assert result.pending_operation.status == "PENDING"
