from __future__ import annotations

import uuid
from datetime import UTC, datetime

from test_business_semantics import parse as parse_text

from app.agent.refund_intent import build_estimate_fee_task, build_prepare_refund_task
from app.agent.state_stage import ConversationBinding
from app.agent.ticketing_context import TicketScopeItem
from app.agent.tool_registry import AgentContext
from app.nlp.intent_rules import detect_intents
from app.nlp.labels import BusinessIntent

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
ORDER_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
ORDER_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
SELF_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
WANG_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")
T_A_OUT = uuid.UUID("aaaaaaaa-1111-1111-1111-111111111111")
T_A_RET = uuid.UUID("aaaaaaaa-2222-2222-2222-222222222222")
T_B_SELF_OUT = uuid.UUID("bbbbbbbb-1111-1111-1111-111111111111")
T_B_SELF_RET = uuid.UUID("bbbbbbbb-2222-2222-2222-222222222222")
T_B_WANG_OUT = uuid.UUID("bbbbbbbb-3333-3333-3333-333333333333")
T_B_WANG_RET = uuid.UUID("bbbbbbbb-4444-4444-4444-444444444444")


def _item(
    ticket_id: uuid.UUID,
    order_id: uuid.UUID,
    passenger_id: uuid.UUID,
    passenger_name: str,
    position: int,
    segment: int,
    leg: int = 1,
    *,
    city_a: str = "武汉",
    city_b: str = "上海",
    status: str = "ISSUED",
) -> TicketScopeItem:
    origin, destination = (city_a, city_b) if segment == 1 else (city_b, city_a)
    return TicketScopeItem(
        ticket_id=ticket_id,
        order_id=order_id,
        order_number="RM-AAA" if order_id == ORDER_A else "RM-BBB",
        passenger_id=passenger_id,
        passenger_name=passenger_name,
        passenger_position=position,
        status=status,
        segment_position=segment,
        leg_position=leg,
        trip_title="武汉至上海往返",
        origin_city=origin,
        origin_station_name=origin,
        destination_city=destination,
        destination_station_name=destination,
        departure_at=NOW,
    )


def _scope() -> tuple[TicketScopeItem, ...]:
    return (
        _item(T_A_OUT, ORDER_A, SELF_ID, "本人", 1, 1),
        _item(T_A_RET, ORDER_A, SELF_ID, "本人", 1, 2),
        _item(T_B_SELF_OUT, ORDER_B, SELF_ID, "本人", 1, 1),
        _item(T_B_SELF_RET, ORDER_B, SELF_ID, "本人", 1, 2),
        _item(T_B_WANG_OUT, ORDER_B, WANG_ID, "小王", 2, 1),
        _item(T_B_WANG_RET, ORDER_B, WANG_ID, "小王", 2, 2),
    )


def _context(scope: tuple[TicketScopeItem, ...] | None = None) -> AgentContext:
    items = _scope() if scope is None else scope
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_order_ids=frozenset({ORDER_A, ORDER_B}),
        allowed_ticket_ids=frozenset(item.ticket_id for item in items),
        order_references={"RM-AAA": ORDER_A, "RM-BBB": ORDER_B},
        ticket_scope=items,
    )


class _Registry:
    def is_available(self, name: str) -> bool:
        return name in {"prepare_refund", "estimate_fee"}


def _binding(order_id: uuid.UUID | None = None) -> ConversationBinding:
    refs = []
    if order_id is not None:
        refs.append({"kind": "order", "id": str(order_id)})
    return ConversationBinding(revision=1, focus={}, result_refs=refs)


def test_refund_intent_rules_confirmation_negative_and_order_query() -> None:
    estimate, _, _ = detect_intents("只退小王的返程要多少钱")
    assert estimate == [BusinessIntent.ESTIMATE_FEE]
    refund, _, _ = detect_intents("退小王的返程票")
    assert refund == [BusinessIntent.REFUND_TICKET]
    for text in ("确认退票", "确认模拟退票"):
        intents, _, invalidated = detect_intents(text)
        assert intents == [BusinessIntent.CONFIRM], text
        assert invalidated is False
    for text in ("先不退票", "不要退票", "不退了"):
        intents, _, _ = detect_intents(text)
        assert intents == [BusinessIntent.CANCEL], text
    for text in ("查看已退票的订单", "确认订单状态"):
        intents, _, _ = detect_intents(text)
        assert BusinessIntent.QUERY_ORDER in intents
        assert BusinessIntent.REFUND_TICKET not in intents
        assert BusinessIntent.CONFIRM not in intents
    invalidated_intents, _, invalidated = detect_intents("确认退票，不过换成周一")
    assert invalidated is True
    assert BusinessIntent.CONFIRM not in invalidated_intents
    assert BusinessIntent.REFUND_TICKET not in invalidated_intents


def test_estimate_and_prepare_refund_task_selection_by_order_passenger_segment() -> None:
    registry = _Registry()
    context = _context(_scope()[2:])  # 订单 B：本人、小王 双人往返
    estimate = parse_text("只退小王的返程要多少钱")
    estimate_task = build_estimate_fee_task(
        estimate, {}, context, registry, _binding(ORDER_B)
    )
    assert estimate_task is not None
    assert estimate_task.tool == "estimate_fee"
    assert estimate_task.params == {
        "order_id": str(ORDER_B),
        "ticket_ids": [str(T_B_WANG_RET)],
        "action": "REFUND",
    }
    prepare = parse_text("退小王的返程票")
    prepare_task = build_prepare_refund_task(
        prepare, {}, context, registry, _binding(ORDER_B)
    )
    assert prepare_task is not None and prepare_task.tool == "prepare_refund"
    assert prepare_task.params == {
        "order_id": str(ORDER_B),
        "ticket_ids": [str(T_B_WANG_RET)],
    }
    all_wang = build_prepare_refund_task(
        parse_text("退小王的票"), {}, context, registry, _binding(ORDER_B)
    )
    assert all_wang is not None
    assert all_wang.params["ticket_ids"] == [str(T_B_WANG_OUT), str(T_B_WANG_RET)]
    everyone_return = build_prepare_refund_task(
        parse_text("退所有人的返程票"), {}, context, registry, _binding(ORDER_B)
    )
    assert everyone_return is not None
    assert set(everyone_return.params["ticket_ids"]) == {
        str(T_B_SELF_RET),
        str(T_B_WANG_RET),
    }
    self_out = build_prepare_refund_task(
        parse_text("退本人的去程票"), {}, context, registry, _binding(ORDER_B)
    )
    assert self_out is not None
    assert self_out.params["ticket_ids"] == [str(T_B_SELF_OUT)]
    city_od = build_prepare_refund_task(
        parse_text("退上海到武汉的票"), {}, context, registry, _binding(ORDER_B)
    )
    assert city_od is not None
    assert all(
        ticket_id.endswith("2222-2222-222222222222") or ticket_id == str(T_B_WANG_RET)
        for ticket_id in city_od.params["ticket_ids"]
    )
    self_ret = build_prepare_refund_task(
        parse_text("只退本人的返程票"), {}, context, registry, _binding(ORDER_B)
    )
    assert self_ret is not None
    assert self_ret.params["ticket_ids"] == [str(T_B_SELF_RET)]


def test_refund_task_selection_ambiguity_unknown_person_and_change_not_estimated() -> None:
    registry = _Registry()
    context = _context(_scope()[2:])
    assert build_prepare_refund_task(
        parse_text("退小赵的返程票"), {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_prepare_refund_task(
        parse_text("只退中间那段"), {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_prepare_refund_task(
        parse_text("只退第3段的票"), {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_prepare_refund_task(
        parse_text("只退上海到北京的票"), {}, context, registry, _binding(ORDER_B)
    ) is None
    change = parse_text("改签小王的返程要多少钱")
    assert build_estimate_fee_task(
        change, {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_estimate_fee_task(
        parse_text("只退小王的返程要多少钱"), {}, _context(()), registry
    ) is None
    # 默认多订单时有歧义；仅当会话结果引用明确指向其中一单时可确定。
    multi_context = _context(_scope())
    assert build_prepare_refund_task(
        parse_text("退本人的返程票"), {}, multi_context, registry
    ) is None
    directed = build_prepare_refund_task(
        parse_text("退本人的返程票"), {}, multi_context, registry, _binding(ORDER_B)
    )
    assert directed is not None and directed.params["order_id"] == str(ORDER_B)


def test_refund_task_explicit_order_and_ticket_ids_and_transfer_segment_legs() -> None:
    registry = _Registry()
    context = _context(_scope()[2:])
    explicit_text = (
        f"申请退票 订单号 RM-BBB 车票 {T_B_WANG_RET} {T_B_SELF_OUT}"
    )
    explicit = build_prepare_refund_task(
        parse_text(explicit_text), {}, context, registry
    )
    assert explicit is not None
    assert explicit.params == {
        "order_id": str(ORDER_B),
        "ticket_ids": [str(T_B_WANG_RET), str(T_B_SELF_OUT)],
    }
    cross_text = (
        f"申请退票 订单号 RM-BBB 车票 {T_B_WANG_RET} {T_A_OUT}"
    )
    cross_items = _scope()
    cross_context = _context(cross_items)
    assert build_prepare_refund_task(
        parse_text(cross_text), {}, cross_context, registry
    ) is None
    transfer_scope = (
        _item(T_A_OUT, ORDER_B, SELF_ID, "本人", 1, 1, 1),
        _item(T_A_RET, ORDER_B, SELF_ID, "本人", 1, 1, 2),
    )
    transfer_context = _context(transfer_scope)
    transfer = build_prepare_refund_task(
        parse_text("退本人的去程票"),
        {},
        transfer_context,
        registry,
        _binding(ORDER_B),
    )
    assert transfer is not None
    assert set(transfer.params["ticket_ids"]) == {str(T_A_OUT), str(T_A_RET)}
    assert build_prepare_refund_task(
        parse_text("退本人的返程票"),
        {},
        transfer_context,
        registry,
        _binding(ORDER_B),
    ) is None
