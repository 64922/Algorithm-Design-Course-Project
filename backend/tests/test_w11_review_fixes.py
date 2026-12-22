from __future__ import annotations

import copy
import uuid

import pytest
from pydantic import ValidationError
from w10_ticketing_support import NOW, create_conversation
from w11_refund_support import (
    build_refund_env,
    counts,
    inventory_snapshot,
    ticket_id,
    ticket_status_map,
)

from app.conversation.state_models import PendingOperation
from app.core.config import Settings
from app.railway.enums import DataSource
from app.ticketing.models import PendingOperationRecord, Ticket
from app.ticketing.refund_evaluation import build_refund_quote
from app.ticketing.refund_schemas import PrepareRefundInput, RefundQuote
from app.ticketing.service import confirm_refund, get_order_details, prepare_refund


def _valid_quote(env) -> dict:  # type: ignore[no-untyped-def]
    first = ticket_id(env.order, passenger_name="本人", segment_position=1)
    second = ticket_id(env.order, passenger_name="小王", segment_position=2)
    with env.database.session() as session:
        quote, _order = build_refund_quote(
            session,
            order_id=env.order.order_id,
            ticket_ids=[first, second],
            now=NOW,
        )
    return quote.model_dump(mode="json")


def test_refund_quote_rejects_inconsistent_passengers_segments_and_impact(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        raw = _valid_quote(env)
        assert RefundQuote.model_validate(raw).order_id == env.order.order_id

        mutations: list[tuple[str, dict]] = []

        missing_passenger = copy.deepcopy(raw)
        missing_passenger["passengers"] = missing_passenger["passengers"][:1]
        mutations.append(("乘客集合缺少票据乘车人", missing_passenger))

        name_mismatch = copy.deepcopy(raw)
        name_mismatch["passengers"][0]["display_name"] = "错名"
        mutations.append(("乘客显示名不一致", name_mismatch))

        position_mismatch = copy.deepcopy(raw)
        position_mismatch["passengers"][0]["position"] = 2
        mutations.append(("乘客位置不一致", position_mismatch))

        unknown_passenger = copy.deepcopy(raw)
        unknown_passenger["tickets"][0]["passenger_id"] = str(uuid.uuid4())
        mutations.append(("票据乘车人不在乘客集合", unknown_passenger))

        segment_fee = copy.deepcopy(raw)
        segment_fee["segments"][0]["total_fee_fen"] += 1
        mutations.append(("分段手续费汇总不一致", segment_fee))

        segment_price_none = copy.deepcopy(raw)
        segment_price_none["segments"][0]["total_price_fen"] = None
        mutations.append(("分段票价合计缺失", segment_price_none))

        segment_refund = copy.deepcopy(raw)
        segment_refund["segments"][0]["total_refund_fen"] += 1
        mutations.append(("分段应退汇总不一致", segment_refund))

        segment_count = copy.deepcopy(raw)
        segment_count["segments"][0]["ticket_count"] += 1
        mutations.append(("分段票数不一致", segment_count))

        segment_legs = copy.deepcopy(raw)
        segment_legs["segments"][0]["leg_positions"] = [2]
        mutations.append(("分段区间不一致", segment_legs))

        segment_names = copy.deepcopy(raw)
        segment_names["segments"][0]["passenger_names"] = ["错名"]
        mutations.append(("分段乘客名不一致", segment_names))

        segment_ids = copy.deepcopy(raw)
        segment_ids["segments"][0]["ticket_ids"] = list(
            raw["segments"][1]["ticket_ids"]
        )
        mutations.append(("分段票集不一致", segment_ids))

        duplicate_segment = copy.deepcopy(raw)
        duplicate_segment["segments"].append(copy.deepcopy(duplicate_segment["segments"][0]))
        mutations.append(("分段重复", duplicate_segment))

        impact_status = copy.deepcopy(raw)
        impact_status["impact"]["order_status_after"] = "REFUNDED"
        mutations.append(("影响订单状态不一致", impact_status))

        impact_count = copy.deepcopy(raw)
        impact_count["impact"]["passenger_count"] = 1
        mutations.append(("影响乘客数不一致", impact_count))

        impact_ticket_count = copy.deepcopy(raw)
        impact_ticket_count["impact"]["ticket_count"] = 1
        mutations.append(("影响票数不一致", impact_ticket_count))

        impact_segments = copy.deepcopy(raw)
        impact_segments["impact"]["segment_positions"] = [1]
        mutations.append(("影响分段列表不一致", impact_segments))

        impact_order = copy.deepcopy(raw)
        impact_order["impact"]["ticket_ids"] = list(
            reversed(impact_order["impact"]["ticket_ids"])
        )
        mutations.append(("影响票序不一致", impact_order))

        impact_duplicate = copy.deepcopy(raw)
        impact_duplicate["impact"]["ticket_ids"] = [
            impact_duplicate["impact"]["ticket_ids"][0],
            impact_duplicate["impact"]["ticket_ids"][0],
        ]
        impact_duplicate["impact"]["ticket_count"] = 2
        mutations.append(("影响票重复", impact_duplicate))

        duplicate_restoration = copy.deepcopy(raw)
        restorations = duplicate_restoration["impact"]["local_inventory_restorations"]
        assert restorations
        restorations.append(copy.deepcopy(restorations[0]))
        mutations.append(("库存返还重复", duplicate_restoration))

        missing_restoration = copy.deepcopy(raw)
        missing_restoration["impact"]["local_inventory_restorations"] = []
        mutations.append(("本地来源缺少库存返还", missing_restoration))

        online_flag = copy.deepcopy(raw)
        online_flag["impact"]["online_snapshot_only"] = True
        mutations.append(("仅快照标记与来源不一致", online_flag))

        real_payment = copy.deepcopy(raw)
        real_payment["impact"]["real_payment"] = True
        mutations.append(("不得产生真实支付", real_payment))

        for _label, payload in mutations:
            with pytest.raises(ValidationError):
                RefundQuote.model_validate(payload)

        # 在线来源不产生本地库存返还；去掉返还并正确标记后应通过校验。
        online = copy.deepcopy(raw)
        online["tickets"][0]["source"] = DataSource.ONLINE_JISU.value
        online["impact"]["online_snapshot_only"] = True
        online["impact"]["local_inventory_restorations"] = [
            item
            for item in online["impact"]["local_inventory_restorations"]
            if item["segment_position"] != 1
        ]
        validated = RefundQuote.model_validate(online)
        assert validated.impact.online_snapshot_only is True
        assert all(
            item.segment_position != 1
            for item in validated.impact.local_inventory_restorations
        )
        # 在线票据仍出现在本地库存返还中时应拒绝。
        with_online_restoration = copy.deepcopy(online)
        with_online_restoration["impact"]["local_inventory_restorations"].append(
            {
                "service_id": raw["tickets"][0]["candidate_id"],
                "candidate_id": raw["tickets"][0]["candidate_id"],
                "seat_type": raw["tickets"][0]["seat_type"],
                "segment_position": 1,
                "leg_position": raw["tickets"][0]["leg_position"],
                "restore_count": 1,
            }
        )
        with pytest.raises(ValidationError):
            RefundQuote.model_validate(with_online_restoration)
    finally:
        env.close()


def _prepare_in_new_conversation(env, targets):  # type: ignore[no-untyped-def]
    conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        quote = prepare_refund(
            session,
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=targets),
            conversation_id=conversation_id,
            now=NOW,
        )
    return quote


def test_refund_confirm_rejects_tampered_ticket_passenger_id_without_side_effects(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_counts = counts(env.database)
        quote = _prepare_in_new_conversation(env, [target])
        with env.database.session() as session:
            row = session.get(Ticket, target)
            assert row is not None
            other = next(
                item.id
                for item in env.ticketing.passengers
                if item.id != row.passenger_id
            )
            row.passenger_id = other
        result = confirm_refund(env.database, quote.operation_id, now=NOW)
        assert result.succeeded is False
        assert result.status == "INVALIDATED"
        assert result.reason_code == "TICKET_CHANGED"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert counts(env.database)["order_events"] == before_counts["order_events"]
        assert counts(env.database)["orders"] == before_counts["orders"]
        with env.database.session() as session:
            pending = session.get(PendingOperationRecord, quote.operation_id)
        assert pending is not None and pending.status == "INVALIDATED"
        assert pending.result is not None
        assert pending.result["reason_code"] == "TICKET_CHANGED"
    finally:
        env.close()


def test_refund_confirm_rejects_tampered_targets_and_quote_without_side_effects(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        targets = [
            ticket_id(env.order, passenger_name="本人", segment_position=1),
            ticket_id(env.order, passenger_name="小王", segment_position=2),
        ]
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_events = counts(env.database)["order_events"]

        def assert_no_side_effects() -> None:
            assert ticket_status_map(env.database) == before_statuses
            assert inventory_snapshot(env.database) == before_inventory
            assert counts(env.database)["order_events"] == before_events
            with env.database.session() as session:
                detail = get_order_details(session, env.order.order_id, now=NOW)
            assert detail is not None and detail.status == "ISSUED"

        def tamper_targets(transform):  # type: ignore[no-untyped-def]
            quote = _prepare_in_new_conversation(env, targets)
            with env.database.session() as session:
                row = session.get(PendingOperationRecord, quote.operation_id)
                assert row is not None and len(row.targets) == 2
                row.targets = transform(list(row.targets))
            result = confirm_refund(env.database, quote.operation_id, now=NOW)
            assert result.succeeded is False
            assert result.status == "FAILED"
            assert result.reason_code == "QUOTE_CORRUPT"
            assert_no_side_effects()
            with env.database.session() as session:
                row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "FAILED"

        tamper_targets(lambda items: list(reversed(items)))
        tamper_targets(lambda items: [items[0], items[0]])
        tamper_targets(lambda items: items[:1])
        tamper_targets(lambda items: [items[0], "not-a-uuid"])

        # 报价 JSON 本身乘客信息不一致时同样按损坏拒绝，不改任何业务数据。
        quote = _prepare_in_new_conversation(env, [targets[0]])
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            tampered = copy.deepcopy(row.quote)
            tampered["passengers"][0]["display_name"] = "被篡改乘客"
            row.quote = tampered
        result = confirm_refund(env.database, quote.operation_id, now=NOW)
        assert result.succeeded is False
        assert result.status == "FAILED"
        assert result.reason_code == "QUOTE_CORRUPT"
        assert_no_side_effects()
        with env.database.session() as session:
            pending = session.get(PendingOperationRecord, quote.operation_id)
        assert pending is not None and pending.status == "FAILED"
    finally:
        env.close()


def test_refund_pending_summary_shared_between_tool_records_and_confirmation_view(
    settings: Settings,
) -> None:
    from app.agent.confirmation_stage import pending_view
    from app.agent.pending_quote import (
        pending_summary_from_quote_data,
        pending_summary_from_snapshot,
    )
    from app.ticketing.common import pending_snapshot

    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        quote = _prepare_in_new_conversation(env, [target])
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            snapshot = pending_snapshot(row)
        view_quote = pending_view(snapshot).quote
        record_quote = pending_summary_from_quote_data(quote)
        assert record_quote == dict(view_quote)
        assert pending_summary_from_snapshot(snapshot) == record_quote
        expected_keys = {
            "quote_type", "fee_fen", "total_amount_fen", "difference_fen",
            "status", "plan_id", "revision", "option_id", "ticket_count",
            "passenger_count", "sources", "segment_positions", "impact_summary",
            "order_id", "order_number", "fee_rule_version", "fee_rule_source",
        }
        assert set(record_quote) == expected_keys
        assert record_quote["order_id"] == str(env.order.order_id)
        assert record_quote["order_number"] == env.order.order_number
        assert record_quote["fee_rule_version"] == quote.fee_rule_version
        assert record_quote["fee_rule_source"] == quote.fee_rule_source
        assert record_quote["segment_positions"] == [2]
        assert record_quote["impact_summary"]
        assert record_quote["sources"] == ["LOCAL_SIMULATED"]
        # 确认阶段视图同步使用同一摘要且保留待办身份字段。
        view = pending_view(snapshot)
        assert isinstance(view, PendingOperation)
        assert view.operation_type == "REFUND"
        assert view.status == "PENDING"
        assert view.targets == [str(target)]
        assert view.quote == record_quote
    finally:
        env.close()
