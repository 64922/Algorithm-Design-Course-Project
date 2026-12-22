from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from w10_ticketing_support import NOW, create_conversation
from w11_refund_support import inventory_snapshot, ticket_status_map
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
    set_candidate_price,
    ticket_snapshot,
)

from app.core.config import Settings
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.errors import QuoteConditionError
from app.ticketing.fee_estimate import estimate_fee
from app.ticketing.refund_rules import (
    RULE_VERSION as REFUND_RULE_VERSION,
)
from app.ticketing.refund_rules import (
    assess_difference_refund_fee,
    load_verified_refund_rule,
)
from app.ticketing.refund_schemas import EstimateFeeInput
from app.ticketing.service import confirm_change, prepare_change

CONFIRM_NOW = NOW + timedelta(minutes=1)


def _snapshot_refund_rule(database):  # type: ignore[no-untyped-def]
    with database.session() as session:
        resolution = load_verified_refund_rule(session, NOW)
    assert resolution.rule is not None
    return resolution.rule


def _prepare_change_env(env, ticket_id: uuid.UUID, candidate_id: uuid.UUID, seat_type):  # type: ignore[no-untyped-def]
    with env.database.session() as session:
        quote = prepare_change(
            session,
            PrepareChangeInput(
                order_id=env.order.order_id,
                ticket_ids=[ticket_id],
                replacements=[
                    TicketReplacement(
                        ticket_id=ticket_id,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    )
                ],
            ),
            conversation_id=create_conversation(env.database),
            now=NOW,
        )
    return quote, None


def test_difference_refund_fee_tiers_rounding_minimum_and_cap(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        refund_rule = _snapshot_refund_rule(env.database)
        now = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
        tiers = [
            (timedelta(days=9), 10000, 0, "FREE"),
            (timedelta(days=8), 10000, 0, "FREE"),
            (timedelta(days=6), 10000, 500, "GE_48H"),
            (timedelta(hours=48), 10000, 500, "GE_48H"),
            (timedelta(hours=30), 10000, 1000, "GE_24H"),
            (timedelta(hours=24), 10000, 1000, "GE_24H"),
            (timedelta(hours=10), 10000, 2000, "LT_24H"),
            (timedelta(hours=-1), 10000, 2000, "AFTER_DEPARTURE_LT_24H"),
        ]
        for delta, difference, expected_fee, expected_tier in tiers:
            assessed = assess_difference_refund_fee(
                difference_fen=difference,
                original_departure_at=now + delta,
                now=now,
                rule=refund_rule,
            )
            assert assessed.fee_fen == expected_fee, (delta, assessed)
            assert assessed.tier_key == expected_tier, (delta, assessed)
            assert assessed.rule_version == REFUND_RULE_VERSION
        # 收费档最低 2 元，封顶不超过差额基数（避免应退为负）
        minimum_cases = [
            (500, 200),
            (300, 200),
            (150, 150),
            (100, 100),
            (1, 1),
        ]
        for difference, expected_fee in minimum_cases:
            assessed = assess_difference_refund_fee(
                difference_fen=difference,
                original_departure_at=now + timedelta(hours=10),
                now=now,
                rule=refund_rule,
            )
            assert assessed.fee_fen == expected_fee, (difference, assessed)
        # 5 角尾数取整
        rounding_cases = [
            (20010, 1000),  # 1000.5 -> 尾数 0.5 < 2.5 角，舍去
            (20300, 1000),  # 1015 -> 尾数 15 < 25，舍去
            (20500, 1050),  # 1025 -> 尾数 25，进位到 1050
            (21000, 1050),  # 1050 -> 1050
        ]
        for difference, expected_fee in rounding_cases:
            assessed = assess_difference_refund_fee(
                difference_fen=difference,
                original_departure_at=now + timedelta(days=6),
                now=now,
                rule=refund_rule,
            )
            assert assessed.fee_fen == expected_fee, (difference, assessed)
        # 免费档为 0
        free = assess_difference_refund_fee(
            difference_fen=20000,
            original_departure_at=now + timedelta(days=10),
            now=now,
            rule=refund_rule,
        )
        assert free.fee_fen == 0 and free.tier_key == "FREE"
    finally:
        env.close()


def test_estimate_and_prepare_require_verified_refund_rule_for_lower_price_change(
    settings: Settings,
) -> None:
    from w12_change_support import set_candidate_price

    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        set_candidate_price(env.database, candidate_id, seat_type.value, 100)
        for mutation in ("disable", "unverify", "tamper", "expire"):
            with env.database.session() as session:
                doc_id = session.execute(
                    text(
                        "SELECT id FROM knowledge_documents "
                        "WHERE source_url = 'https://kyfw.12306.cn/otn/gonggao/windowRefund.html'"
                    )
                ).scalar_one()
                if mutation == "disable":
                    session.execute(
                        text("UPDATE knowledge_documents SET enabled = 0 WHERE id = :id"),
                        {"id": doc_id},
                    )
                elif mutation == "unverify":
                    session.execute(
                        text("UPDATE knowledge_documents SET verified_at = NULL WHERE id = :id"),
                        {"id": doc_id},
                    )
                elif mutation == "expire":
                    session.execute(
                        text(
                            "UPDATE knowledge_documents SET expires_at = '2020-01-01' "
                            "WHERE id = :id"
                        ),
                        {"id": doc_id},
                    )
                else:
                    session.execute(
                        text(
                            "UPDATE knowledge_chunks SET content = content || '（篡改）' "
                            "WHERE document_id = :id AND position = 5"
                        ),
                        {"id": doc_id},
                    )
            with env.database.session() as session:
                estimate = estimate_fee(
                    session,
                    EstimateFeeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[target],
                        action="CHANGE",
                        replacement_id=candidate_id,
                        replacement_seat_type=seat_type,
                    ),
                    now=NOW,
                )
            assert estimate.total_fee_fen is None, mutation
            assert estimate.total_price_difference_fen is None, mutation
            assert estimate.total_settlement_fen is None, mutation
            assert estimate.total_change_fee_fen is None, mutation
            assert estimate.total_difference_refund_fee_fen is None, mutation
            assert estimate.difference_fee_rule_version is None, mutation
            assert estimate.difference_fee_rule_source is None, mutation
            assert estimate.reason_code == "REFUND_RULE_UNAVAILABLE", mutation
            item = estimate.items[0]
            assert item.fee_fen is None, mutation
            assert item.change_fee_fen is None, mutation
            assert item.difference_refund_fee_fen is None, mutation
            assert item.price_difference_fen is None, mutation
            assert item.reason_code == "REFUND_RULE_UNAVAILABLE", mutation
            from w10_ticketing_support import create_conversation, table_counts

            before_counts = table_counts(env.database)
            with env.database.session() as session:
                from app.ticketing.service import prepare_change

                with pytest.raises(QuoteConditionError) as refuse:
                    prepare_change(
                        session,
                        PrepareChangeInput(
                            order_id=env.order.order_id,
                            ticket_ids=[target],
                            replacements=[
                                TicketReplacement(
                                    ticket_id=target,
                                    candidate_id=candidate_id,
                                    seat_type=seat_type,
                                )
                            ],
                        ),
                        conversation_id=create_conversation(env.database),
                        now=NOW,
                    )
            assert refuse.value.code == "REFUND_RULE_UNAVAILABLE", mutation
            assert (
                table_counts(env.database)["pending_operations"]
                == before_counts["pending_operations"]
            )
            # 恢复退票文档后继续下一项变异
            with env.database.session() as session:
                session.execute(
                    text(
                        "UPDATE knowledge_documents SET enabled = 1, verified_at = '2026-12-20', "
                        "expires_at = NULL WHERE source_url = "
                        "'https://kyfw.12306.cn/otn/gonggao/windowRefund.html'"
                    )
                )
                session.execute(
                    text(
                        "UPDATE knowledge_chunks SET content = REPLACE(content, '（篡改）', '') "
                        "WHERE position = 5"
                    )
                )
    finally:
        env.close()


def test_change_lower_price_invalidated_when_refund_rule_content_changes(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        old_snap = ticket_snapshot(env.database, target)
        candidate_id, seat_type, _, _ = pick_replacement(
            env.database, target, exclude_candidate_id=old_snap.candidate_id
        )
        set_candidate_price(
            env.database, candidate_id, seat_type.value, old_snap.price_fen - 1500
        )
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        assert quote.difference_refund_fee_fen == 200
        assert quote.difference_fee_rule_version == "12306-window-refund@2026-12-20#qa-5"
        with env.database.session() as session:
            from sqlalchemy import text

            doc_id = session.execute(
                text(
                    "SELECT id FROM knowledge_documents "
                    "WHERE source_url = 'https://kyfw.12306.cn/otn/gonggao/windowRefund.html'"
                )
            ).scalar_one()
            session.execute(
                text(
                    "UPDATE knowledge_chunks SET content = content || '（变更）' "
                    "WHERE document_id = :id AND position = 5"
                ),
                {"id": doc_id},
            )
        invalidated = confirm_change(
            env.database, quote.operation_id, now=CONFIRM_NOW
        )
        assert invalidated.status == "INVALIDATED"
        assert invalidated.reason_code == "REFUND_RULE_UNAVAILABLE"
        assert not invalidated.succeeded
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()
