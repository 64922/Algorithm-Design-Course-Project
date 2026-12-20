from __future__ import annotations

from datetime import timedelta
from typing import Any

from state_tracking_support import NOW

from app.conversation.display_refs import DisplayItem, create_display_collection
from app.conversation.reference_resolver import resolve_reference_update
from app.conversation.state_models import SessionMemory, parse_working_memory
from app.conversation.state_tracker import evolve_conversation_state
from app.conversation.state_updates import SOURCE_PRIORITY
from app.nlp.labels import BusinessIntent
from app.nlp.schemas import (
    LocalModelInfo,
    ParseResult,
    StateUpdate,
    SupervisorPrediction,
    UpdateTarget,
)


def _parse(
    text: str,
    updates: list[StateUpdate] | None = None,
    *,
    intents: tuple[str, ...] = ("PLAN_TRIP",),
) -> ParseResult:
    updates = list(updates or [])
    return ParseResult(
        raw_text=text,
        session_time="2026-12-20T10:00:00+08:00",
        business_intents=[BusinessIntent(item) for item in intents],
        requested_attributes=[],
        supervisor=SupervisorPrediction(),
        local_model=LocalModelInfo(status="OK"),
        normalized_fields=list(updates),
        state_updates=list(updates),
        missing_fields=[],
        next_question_fields=[],
        applied=True,
    )


def _update(
    field: str,
    value: Any,
    *,
    op: str = "SET",
    source: str = "USER_EXPLICIT",
    kind: str = "PLAN",
) -> StateUpdate:
    return StateUpdate(
        op=op,  # type: ignore[arg-type]
        field=field,
        value=value,
        raw_text=str(value),
        source=source,  # type: ignore[arg-type]
        target=UpdateTarget(kind=kind),  # type: ignore[arg-type]
    )


def _collections():
    outbound = create_display_collection(
        "set-out",
        [
            create_item(1, "O1", "OUTBOUND"),
            create_item(2, "O2", "OUTBOUND"),
        ],
        display_version=1,
        kind="OUTBOUND",
        queried_at=NOW - timedelta(minutes=5),
        expires_at=NOW + timedelta(minutes=30),
    )
    returned = create_display_collection(
        "set-ret",
        [
            create_item(1, "R1", "RETURN"),
            create_item(2, "R2", "RETURN"),
        ],
        display_version=2,
        kind="RETURN",
        queried_at=NOW - timedelta(minutes=5),
        expires_at=NOW + timedelta(minutes=30),
    )
    return outbound, returned


def create_item(position: int, stable_id: str, kind: str) -> DisplayItem:
    return DisplayItem(position=position, stable_id=stable_id, kind=kind)


def test_current_reference_filters_kind_and_uses_unified_expiry_calculation() -> None:
    outbound, returned = _collections()
    session = SessionMemory(display_collections=[outbound, returned], active_collection_id=None)
    binding, clarification = resolve_reference_update(
        _update("outbound_option", "CURRENT", op="REFERENCE"),
        [outbound, returned],
        session,
        NOW,
    )
    assert clarification is None and binding is not None
    assert binding.collection_id == "set-out"
    assert binding.stable_id == "O1"
    assert binding.stale is False
    assert binding.requires_revalidation is False

    # 未指定 active 且存在多个结果集时先澄清。
    binding2, clarification2 = resolve_reference_update(
        _update("options_reference", "CURRENT", op="REFERENCE"),
        [outbound, returned],
        session,
        NOW,
    )
    assert binding2 is None and clarification2 is not None
    assert clarification2.code == "REFERENCE_AMBIGUOUS"

    active_session = SessionMemory(
        display_collections=[outbound, returned],
        active_collection_id="set-ret",
    )
    active_binding, active_clarification = resolve_reference_update(
        _update("options_reference", "CURRENT", op="REFERENCE"),
        [outbound, returned],
        active_session,
        NOW,
    )
    assert active_clarification is None and active_binding is not None
    assert active_binding.collection_id == "set-ret"
    assert active_binding.stable_id == "R1"

    expired = create_display_collection(
        "set-expired",
        [create_item(1, "E1", "OUTBOUND")],
        kind="OUTBOUND",
        queried_at=NOW - timedelta(hours=1),
        expires_at=NOW - timedelta(seconds=1),
    )
    stale_binding, stale_clarification = resolve_reference_update(
        _update("outbound_option", "CURRENT", op="REFERENCE"),
        [expired],
        SessionMemory(display_collections=[expired], active_collection_id="set-expired"),
        NOW,
    )
    assert stale_clarification is None and stale_binding is not None
    assert stale_binding.stale is True
    assert stale_binding.requires_revalidation is True
    assert stale_binding.revalidation_tool == "check_availability"


def test_trip_reference_never_binds_candidate_display_without_bound_plan() -> None:
    outbound, _returned = _collections()
    session = SessionMemory(
        display_collections=[outbound], active_collection_id="set-out"
    )
    for field, op, value in (
        ("trip_reference", "REFERENCE", "CURRENT"),
        ("trip_reference", "REFERENCE", "2"),
    ):
        binding, clarification = resolve_reference_update(
            _update(field, value, op=op), [outbound], session, NOW
        )
        assert binding is None
        assert clarification is not None
        assert clarification.code in {"REFERENCE_NOT_FOUND", "REFERENCE_AMBIGUOUS"}

    evolution = evolve_conversation_state(
        focus={
            "session_memory": session.model_dump(mode="json"),
            "working_memory": parse_working_memory({}).model_dump(mode="json"),
        },
        slots={},
        summary=None,
        result_refs=[],
        parse_result=_parse(
            "继续当前行程",
            updates=[_update("trip_reference", "CURRENT", op="REFERENCE")],
            intents=("PLAN_TRIP",),
        ),
        now=NOW,
    )
    assert evolution.outcome.resolved_references == []
    assert evolution.outcome.clarifications
    assert "trip_reference" not in parse_working_memory(evolution.focus).slots.get("PLAN", {})


def test_context_cannot_override_requirement_and_priority_stays_consistent() -> None:
    turn1 = evolve_conversation_state(
        focus={},
        slots={},
        summary=None,
        result_refs=[],
        parse_result=_parse("从武汉出发", updates=[_update("origin", "武汉")]),
        now=NOW,
    )
    slot1 = parse_working_memory(turn1.focus).slots["PLAN"]["origin"]
    assert slot1.source == "USER_EXPLICIT"
    assert slot1.priority == SOURCE_PRIORITY["USER_EXPLICIT"]

    turn2 = evolve_conversation_state(
        focus=turn1.focus,
        slots=turn1.slots,
        summary=None,
        result_refs=[],
        parse_result=_parse(
            "可能是北京",
            updates=[_update("origin", "北京", source="CONTEXT")],
        ),
        now=NOW,
    )
    slot2 = parse_working_memory(turn2.focus).slots["PLAN"]["origin"]
    assert slot2.value == "武汉"
    assert slot2.source == "SESSION_REQUIREMENT"
    assert slot2.priority == SOURCE_PRIORITY["SESSION_REQUIREMENT"]
    for fields in parse_working_memory(turn2.focus).slots.values():
        for slot in fields.values():
            assert slot.priority == SOURCE_PRIORITY[slot.source]

    turn3 = evolve_conversation_state(
        focus=turn2.focus,
        slots=turn2.slots,
        summary=None,
        result_refs=[],
        parse_result=_parse(
            "改从上海出发", updates=[_update("origin", "上海", source="USER_EXPLICIT")]
        ),
        now=NOW,
    )
    slot3 = parse_working_memory(turn3.focus).slots["PLAN"]["origin"]
    assert slot3.value == "上海"
    assert slot3.source == "USER_EXPLICIT"
    assert slot3.priority == SOURCE_PRIORITY["USER_EXPLICIT"]


def test_same_turn_conflicts_cover_set_add_remove_but_allow_disjoint_operations() -> None:
    cases = [
        [
            _update("origin", "上海"),
            _update("origin", "上海", op="REMOVE"),
        ],
        [
            _update("preferred_seat", ["二等座"], op="ADD"),
            _update("preferred_seat", ["二等座"], op="REMOVE"),
        ],
        [
            _update("preferred_seat", ["二等座"], op="SET"),
            _update("preferred_seat", ["二等座"], op="ADD"),
        ],
    ]
    for updates in cases:
        evolution = evolve_conversation_state(
            focus={},
            slots={},
            summary=None,
            result_refs=[],
            parse_result=_parse("冲突", updates=updates),
            now=NOW,
        )
        assert any(
            item.code == "UPDATE_CONFLICT"
            for item in evolution.outcome.clarifications
        )
        working = parse_working_memory(evolution.focus)
        assert working.slots.get("PLAN", {}) == {}

    legal = evolve_conversation_state(
        focus={},
        slots={},
        summary=None,
        result_refs=[],
        parse_result=_parse(
            "合法组合",
            updates=[
                _update("preferred_seat", ["一等座"], op="ADD"),
                _update("preferred_seat", ["二等座"], op="REMOVE"),
            ],
        ),
        now=NOW,
    )
    assert legal.outcome.clarifications == []
    assert (
        parse_working_memory(legal.focus).slots["PLAN"]["preferred_seat"].value
        == ["一等座"]
    )
