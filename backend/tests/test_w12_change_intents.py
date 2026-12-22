from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from test_business_semantics import parse as parse_text

from app.agent.change_intent import (
    build_change_estimate_task,
    build_prepare_change_task,
)
from app.agent.state_stage import ConversationBinding
from app.agent.ticketing_context import ChangeCandidateItem, TicketScopeItem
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
CAND_1 = uuid.UUID("cccccccc-1111-1111-1111-111111111111")
CAND_2 = uuid.UUID("cccccccc-2222-2222-2222-222222222222")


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
    seat: str = "SECOND_CLASS",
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
        departure_at=NOW + timedelta(days=6 if segment == 1 else 7),
        candidate_id=uuid.uuid4(),
        seat_type=seat,
        origin_station_code="WHN" if segment == 1 else "AOH",
        destination_station_code="AOH" if segment == 1 else "WHN",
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


def _candidates() -> tuple[ChangeCandidateItem, ...]:
    return (
        ChangeCandidateItem(
            candidate_id=CAND_1,
            train_number="G1022",
            origin_station_code="AOH",
            origin_station_name="上海虹桥",
            origin_city="上海",
            destination_station_code="WHN",
            destination_station_name="武汉",
            destination_city="武汉",
            departure_at=NOW + timedelta(days=8),
            arrival_at=NOW + timedelta(days=8, hours=4),
            seat_type="SECOND_CLASS",
            price_fen=10000,
            remaining=5,
        ),
        ChangeCandidateItem(
            candidate_id=CAND_2,
            train_number="G3096",
            origin_station_code="AOH",
            origin_station_name="上海虹桥",
            origin_city="上海",
            destination_station_code="WHN",
            destination_station_name="武汉",
            destination_city="武汉",
            departure_at=NOW + timedelta(days=8, hours=2),
            arrival_at=NOW + timedelta(days=8, hours=6),
            seat_type="SECOND_CLASS",
            price_fen=12000,
            remaining=3,
        ),
    )


def _context(
    scope: tuple[TicketScopeItem, ...] | None = None,
    candidates: tuple[ChangeCandidateItem, ...] | None = None,
) -> AgentContext:
    items = _scope() if scope is None else scope
    cands = _candidates() if candidates is None else candidates
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_order_ids=frozenset({ORDER_A, ORDER_B}),
        allowed_ticket_ids=frozenset(item.ticket_id for item in items),
        allowed_candidate_ids=frozenset(item.candidate_id for item in cands),
        order_references={"RM-AAA": ORDER_A, "RM-BBB": ORDER_B},
        ticket_scope=items,
        change_candidates=cands,
    )


class _Registry:
    def is_available(self, name: str) -> bool:
        return name in {"prepare_change", "estimate_fee"}


def _binding(order_id: uuid.UUID | None = None) -> ConversationBinding:
    refs = []
    if order_id is not None:
        refs.append({"kind": "order", "id": str(order_id)})
    return ConversationBinding(revision=1, focus={}, result_refs=refs)


def test_change_intent_rules_confirm_and_invalidated() -> None:
    intents, _, _ = detect_intents("申请改签小王的返程")
    assert intents == [BusinessIntent.CHANGE_TICKET]
    for text in ("确认改签", "确认模拟改签"):
        intents, _, invalidated = detect_intents(text)
        assert intents == [BusinessIntent.CONFIRM], text
        assert invalidated is False
    changed_intents, _, invalidated = detect_intents("确认改签，不过换成周一")
    assert invalidated is True
    assert BusinessIntent.CONFIRM not in changed_intents
    assert BusinessIntent.CHANGE_TICKET not in changed_intents
    for text in ("查看已改签的订单", "改签多少钱"):
        intents, _, _ = detect_intents(text)
        assert BusinessIntent.CHANGE_TICKET not in intents, text


def test_change_explicit_message_binds_exact_replacement_and_targets() -> None:
    registry = _Registry()
    context = _context(_scope()[2:])
    text = (
        f"申请改签 订单号 RM-BBB 车票 {T_B_WANG_RET} 替代 {CAND_1} 席别 SECOND_CLASS"
    )
    parse = parse_text(text)
    assert BusinessIntent.CHANGE_TICKET in parse.business_intents
    task = build_prepare_change_task(
        parse, {}, context, registry, _binding(ORDER_B)
    )
    assert task is not None and task.tool == "prepare_change"
    assert task.params == {
        "order_id": str(ORDER_B),
        "ticket_ids": [str(T_B_WANG_RET)],
        "replacements": [
            {
                "ticket_id": str(T_B_WANG_RET),
                "candidate_id": str(CAND_1),
                "seat_type": "SECOND_CLASS",
            }
        ],
    }
    estimate = build_change_estimate_task(
        parse_text(
            f"改签 订单号 RM-BBB 车票 {T_B_WANG_RET} 替代 {CAND_2} 席别 SECOND_CLASS 要多少钱"
        ),
        {},
        context,
        registry,
        _binding(ORDER_B),
    )
    assert estimate is not None and estimate.tool == "estimate_fee"
    assert estimate.params["action"] == "CHANGE"
    assert estimate.params["replacements"][0]["candidate_id"] == str(CAND_2)
    # 多票逐票映射
    multi_text = (
        f"申请改签 订单号 RM-BBB 车票 {T_B_WANG_RET} 替代 {CAND_1} 席别 SECOND_CLASS "
        f"车票 {T_B_SELF_RET} 替代 {CAND_2} 席别 SECOND_CLASS"
    )
    multi = build_prepare_change_task(
        parse_text(multi_text), {}, context, registry, _binding(ORDER_B)
    )
    assert multi is not None
    replacements = {
        item["ticket_id"]: item["candidate_id"]
        for item in multi.params["replacements"]
    }
    assert replacements == {str(T_B_WANG_RET): str(CAND_1), str(T_B_SELF_RET): str(CAND_2)}


def test_change_natural_train_seat_binding_ambiguity_and_guards() -> None:
    registry = _Registry()
    context = _context(_scope()[2:])
    natural = parse_text("改签小王的返程到 G1022 二等座")
    assert BusinessIntent.CHANGE_TICKET in natural.business_intents
    task = build_prepare_change_task(
        natural, {}, context, registry, _binding(ORDER_B)
    )
    assert task is not None
    assert task.params["ticket_ids"] == [str(T_B_WANG_RET)]
    assert task.params["replacements"] == [
        {
            "ticket_id": str(T_B_WANG_RET),
            "candidate_id": str(CAND_1),
            "seat_type": "SECOND_CLASS",
        }
    ]
    estimate = build_change_estimate_task(
        parse_text("改签小王的返程到 G1022 二等座要多少钱"),
        {}, context, registry, _binding(ORDER_B),
    )
    assert estimate is not None and estimate.tool == "estimate_fee"
    # 未指定替代车次 / 未知车次 / 跨单 / 未知乘客 / 段歧义均不派发
    assert build_prepare_change_task(
        parse_text("申请改签小王的返程"), {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_prepare_change_task(
        parse_text("改签小王的返程到 G9999 二等座"),
        {}, context, registry, _binding(ORDER_B),
    ) is None
    assert build_prepare_change_task(
        parse_text("改签小赵的返程到 G1022 二等座"),
        {}, context, registry, _binding(ORDER_B),
    ) is None
    assert build_prepare_change_task(
        parse_text("改签只退上海到北京的票到 G1022 二等座"),
        {}, context, registry, _binding(ORDER_B),
    ) is None
    # 多个车次号不猜测
    assert build_prepare_change_task(
        parse_text("改签小王的返程到 G1022 G3096 二等座"),
        {}, context, registry, _binding(ORDER_B),
    ) is None
    # 多订单歧义默认不派发，结果引用明确指向时可确定
    multi = _context(_scope())
    assert build_prepare_change_task(
        parse_text("改签本人的返程到 G1022 二等座"),
        {}, multi, registry,
    ) is None
    directed = build_prepare_change_task(
        parse_text("改签本人的返程到 G1022 二等座"),
        {}, multi, registry, _binding(ORDER_B),
    )
    assert directed is not None and directed.params["order_id"] == str(ORDER_B)
    # 显式替代车次不在授权候选集合或票号不属于订单
    bad_candidate_text = (
        f"申请改签 订单号 RM-BBB 车票 {T_B_WANG_RET} 替代 {uuid.uuid4()} 席别 SECOND_CLASS"
    )
    assert build_prepare_change_task(
        parse_text(bad_candidate_text), {}, context, registry, _binding(ORDER_B)
    ) is None
    cross_text = (
        f"申请改签 订单号 RM-BBB 车票 {T_B_WANG_RET} 替代 {CAND_1} 席别 SECOND_CLASS "
        f"车票 {T_A_RET} 替代 {CAND_1} 席别 SECOND_CLASS"
    )
    assert build_prepare_change_task(
        parse_text(cross_text), {}, context, registry, _binding(ORDER_B)
    ) is None
    # 退票估算/准备不因改签意图误派发
    assert build_change_estimate_task(
        parse_text("只退小王的返程要多少钱"), {}, context, registry, _binding(ORDER_B)
    ) is None
    assert build_prepare_change_task(
        parse_text("退小王的返程票"), {}, context, registry, _binding(ORDER_B)
    ) is None
