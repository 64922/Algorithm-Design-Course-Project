from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from w10_ticketing_support import NOW
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
)

from app.core.config import Settings
from app.ticketing.change_rules import (
    RULE_VERSION,
    assess_change_fee,
    load_verified_change_rule,
)
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.refund_rules import (
    RULE_SOURCE_LABEL as REFUND_RULE_SOURCE_LABEL,
)
from app.ticketing.refund_rules import (
    RULE_VERSION as REFUND_RULE_VERSION,
)
from app.ticketing.refund_rules import (
    RefundFeeRule,
    load_verified_refund_rule,
)
from app.ticketing.refund_schemas import (
    EstimateFeeInput,
    PrepareRefundInput,
)


def _snapshot_rule(database):  # type: ignore[no-untyped-def]
    with database.session() as session:
        resolution = load_verified_change_rule(session, NOW)
    assert resolution.rule is not None
    return resolution.rule


def _snapshot_refund_rule(database):  # type: ignore[no-untyped-def]
    with database.session() as session:
        resolution = load_verified_refund_rule(session, NOW)
    assert resolution.rule is not None
    return resolution.rule


def test_verified_change_rule_binding_tiers_rounding_and_boundaries(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        rule = _snapshot_rule(env.database)
        refund_rule: RefundFeeRule = _snapshot_refund_rule(env.database)
        assert refund_rule.version == REFUND_RULE_VERSION == (
            "12306-window-refund@2026-12-20#qa-5"
        )
        assert rule.version == RULE_VERSION == "12306-window-endorse@2026-12-20#qa-9"
        assert "改签" in rule.source_label and "问答 9" in rule.source_label
        now = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
        old_price = 10000

        def assess(price: int, hours: float, new_date_offset_days: int):
            old_dep = now + timedelta(hours=hours)
            new_dep = (old_dep + timedelta(days=new_date_offset_days)).replace(
                hour=12, minute=0
            )
            if new_dep <= old_dep:
                new_dep = old_dep + timedelta(hours=2)
            return assess_change_fee(
                original_price_fen=old_price,
                new_price_fen=price,
                original_departure_at=old_dep,
                new_departure_at=new_dep,
                now=now,
                rule=rule,
                refund_rule=refund_rule,
            )

        # >=48h 免费（无论新车票日期）
        far = assess_change_fee(
            original_price_fen=old_price,
            new_price_fen=12000,
            original_departure_at=now + timedelta(hours=50),
            new_departure_at=now + timedelta(hours=80),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert far.eligible and far.fee_fen == 0 and far.price_difference_fen == 2000
        assert far.change_fee_fen == 0 and far.difference_refund_fee_fen == 0
        assert far.difference_fee_rule_version is None
        assert far.settlement_fen == 2000 and far.tier_key == "GE_48H"
        # <48h 改到原乘车日期及以前改签费免费；新票更低，差额按退票规则 30h 档 10% 收费
        earlier = assess_change_fee(
            original_price_fen=old_price,
            new_price_fen=8000,
            original_departure_at=now + timedelta(hours=30),
            new_departure_at=now + timedelta(hours=10),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert earlier.eligible and earlier.change_fee_fen == 0
        assert earlier.fee_fen == 200
        assert earlier.difference_refund_fee_fen == 200
        assert earlier.difference_fee_rule_version == REFUND_RULE_VERSION
        assert earlier.difference_fee_rule_source == REFUND_RULE_SOURCE_LABEL
        assert earlier.price_difference_fen == -2000
        assert earlier.settlement_fen == -1800
        assert earlier.tier_key == "LT_48H_SAME_OR_EARLIER_DATE"
        # 24~48h 改到之后按低票价 5%
        mid = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=12000,
            original_departure_at=now + timedelta(hours=30),
            new_departure_at=now + timedelta(days=2),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert mid.eligible and mid.fee_fen == 500 and mid.price_difference_fen == 2000
        assert mid.change_fee_fen == 500 and mid.difference_refund_fee_fen == 0
        assert mid.settlement_fen == 2500
        assert mid.tier_key == "GE_24H_LT_48H_NEXT_DATE"
        # <24h 改到之后按低票价 15%；新票更低时差额另按退票不足 24h 20% 收费
        near = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=8000,
            original_departure_at=now + timedelta(hours=10),
            new_departure_at=now + timedelta(days=2),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert near.eligible
        assert near.change_fee_fen == 1200 and near.difference_refund_fee_fen == 400
        assert near.fee_fen == 1600
        assert near.price_difference_fen == -2000
        assert near.settlement_fen == -400
        assert near.tier_key == "LT_24H_NEXT_DATE"
        # 走 10h 分支：assess() 生成 alternate datetime，确认差额费用为 400
        near_shorter = assess(8000, 10, 2)
        assert near_shorter.eligible and near_shorter.difference_refund_fee_fen == 400
        # 尾数以 5 角为单位取整（与已核验退票规则同一实现口径）
        rounding_cases = [
            (10010, 1500),  # 1501.5 -> 1500
            (10200, 1550),  # 1530 -> 1550
            (12345, 1850),  # 1851.75 -> 1850
            (20000, 3000),  # 3000 -> 3000
        ]
        for price, expected_fee in rounding_cases:
            assessed = assess_change_fee(
                original_price_fen=price,
                new_price_fen=price,
                original_departure_at=now + timedelta(hours=10),
                new_departure_at=now + timedelta(days=2),
                now=now,
                rule=rule,
                refund_rule=refund_rule,
            )
            assert assessed.fee_fen == expected_fee, (price, assessed)
        # 开车后当日改签当日其他列车免费；次日及以后 40%
        departed = now - timedelta(hours=1)
        same_day = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=10000,
            original_departure_at=departed,
            new_departure_at=now + timedelta(hours=3),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert same_day.eligible and same_day.fee_fen == 0
        assert same_day.tier_key == "AFTER_DEPARTURE_SAME_DAY"
        next_day = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=12000,
            original_departure_at=departed,
            new_departure_at=now + timedelta(days=1),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert next_day.eligible and next_day.fee_fen == 4000
        assert next_day.settlement_fen == 6000
        assert next_day.tier_key == "AFTER_DEPARTURE_NEXT_DAY"
        # 开车后新票更低：差额按官方问答 5 开车后 20% 计费
        departed_lower = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=8000,
            original_departure_at=departed,
            new_departure_at=now + timedelta(hours=3),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert departed_lower.eligible
        assert departed_lower.change_fee_fen == 0
        assert departed_lower.difference_refund_fee_fen == 400
        assert departed_lower.fee_fen == 400
        assert departed_lower.settlement_fen == -1600
        assert departed_lower.tier_key == "AFTER_DEPARTURE_SAME_DAY"
        # 已过乘车日期不再办理确定金额；替代车次已开车不报确定金额
        ended = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=10000,
            original_departure_at=now - timedelta(days=2),
            new_departure_at=now + timedelta(hours=1),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert not ended.eligible and ended.fee_fen is None
        assert ended.reason_code == "AFTER_DEPARTURE_DAY_END"
        departed_repl = assess_change_fee(
            original_price_fen=10000,
            new_price_fen=10000,
            original_departure_at=now + timedelta(hours=30),
            new_departure_at=now - timedelta(minutes=1),
            now=now,
            rule=rule,
            refund_rule=refund_rule,
        )
        assert not departed_repl.eligible
        assert departed_repl.reason_code == "REPLACEMENT_DEPARTED"
    finally:
        env.close()



def test_change_rule_unavailable_when_missing_disabled_unverified_or_content_changed(
    settings: Settings,
) -> None:
    env = build_change_env(settings, with_knowledge=False)
    try:
        with env.database.session() as session:
            resolution = load_verified_change_rule(session, NOW)
        assert resolution.rule is None
        assert resolution.reason_code == "CHANGE_RULE_UNAVAILABLE"
    finally:
        env.close()
    for mutation in ("disable", "unverify", "tamper", "expire"):
        env = build_change_env(settings)
        try:
            with env.database.session() as session:
                doc_id = session.execute(
                    text(
                        "SELECT id FROM knowledge_documents "
                        "WHERE source_url = 'https://kyfw.12306.cn/otn/gonggao/windowEndorse.html'"
                    )
                ).scalar_one()
                if mutation == "disable":
                    session.execute(
                        text("UPDATE knowledge_documents SET enabled = 0 WHERE id = :id"),
                        {"id": doc_id},
                    )
                elif mutation == "unverify":
                    session.execute(
                        text(
                            "UPDATE knowledge_documents SET verified_at = NULL WHERE id = :id"
                        ),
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
                            "WHERE document_id = :id AND position = 9"
                        ),
                        {"id": doc_id},
                    )
            with env.database.session() as session:
                resolution = load_verified_change_rule(session, NOW)
            assert resolution.rule is None, mutation
            assert resolution.reason_code == "CHANGE_RULE_UNAVAILABLE", mutation
        finally:
            env.close()


def test_change_schema_validation_and_quote_consistency(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(
            env.database, target, prefer_higher_price_than=10000
        )
        with pytest.raises(ValueError):
            EstimateFeeInput(
                order_id=env.order.order_id,
                ticket_ids=[target],
                action="CHANGE",
            )
        with pytest.raises(ValueError):
            EstimateFeeInput(
                order_id=env.order.order_id,
                ticket_ids=[target],
                action="CHANGE",
                replacement_id=candidate_id,
                replacements=[
                    TicketReplacement(
                        ticket_id=target, candidate_id=candidate_id, seat_type=seat_type
                    )
                ],
            )
        with pytest.raises(ValueError):
            PrepareChangeInput(
                order_id=env.order.order_id,
                ticket_ids=[target],
                replacements=[
                    TicketReplacement(
                        ticket_id=uuid.uuid4(),
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    )
                ],
            )
        with pytest.raises(ValueError):
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[])
        from app.ticketing.refund_schemas import EstimateFeeData, FeeItem

        with pytest.raises(ValueError):
            FeeItem(
                ticket_id=target,
                fee_fen=100,
                change_fee_fen=40,
                difference_refund_fee_fen=50,
            )
        with pytest.raises(ValueError):
            FeeItem(
                ticket_id=target,
                fee_fen=None,
                change_fee_fen=40,
                difference_refund_fee_fen=0,
            )
        valid_fee = FeeItem(
            ticket_id=target,
            fee_fen=100,
            change_fee_fen=40,
            difference_refund_fee_fen=60,
        )
        assert valid_fee.change_fee_fen == 40
        assert valid_fee.difference_refund_fee_fen == 60
        with pytest.raises(ValueError):
            EstimateFeeData(
                order_id=env.order.order_id,
                action="CHANGE",
                total_fee_fen=100,
                total_change_fee_fen=40,
                total_difference_refund_fee_fen=50,
            )
        with pytest.raises(ValueError):
            EstimateFeeData(
                order_id=env.order.order_id,
                action="REFUND",
                total_change_fee_fen=0,
            )
    finally:
        env.close()
