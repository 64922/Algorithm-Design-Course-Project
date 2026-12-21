from __future__ import annotations

from app.rag.qa_resolution import KnowledgeTurn, resolve_knowledge_query


def test_resolution_preserves_original_question_subject_time_and_negation() -> None:
    question = "开车前48小时以上不办理退票吗？"
    resolution = resolve_knowledge_query(question, explicit_intents=["QUERY_POLICY"])
    assert resolution.original_query == question
    assert resolution.is_knowledge is True
    assert resolution.topic == "REFUND"
    assert resolution.resolved_query == question
    assert "不办理" in resolution.negation
    assert any("48小时" in term for term in resolution.time_terms)
    assert "退票" in resolution.subject_terms
    assert resolution.conditions == {"policy_topic": "REFUND"}
    assert resolution.explanation


def test_student_follow_up_carries_topic_and_subject_without_fabricating() -> None:
    history = [
        KnowledgeTurn(role="user", content="学生优惠票怎么买？"),
        KnowledgeTurn(role="assistant", content="请参考学生优惠票购买条件。"),
    ]
    resolution = resolve_knowledge_query("那毕业生呢？", history=history)
    assert resolution.original_query == "那毕业生呢？"
    assert resolution.is_knowledge is True
    assert resolution.is_followup is True
    assert resolution.topic == "STUDENT_TICKET"
    assert resolution.topic_changed is False
    assert resolution.followed_from == "学生优惠票怎么买？"
    assert "毕业生" in resolution.resolved_query
    assert "学生优惠票" in resolution.resolved_query
    assert resolution.conditions == {"policy_topic": "STUDENT_TICKET"}
    assert any("上一问" in item for item in resolution.explanation)
    assert "博士" not in resolution.resolved_query


def test_after_departure_refund_follow_up_supplies_abnormal_reason_condition() -> None:
    history = [KnowledgeTurn(role="user", content="列车已经开了还能退票吗？")]
    abnormal = resolve_knowledge_query("列车晚点了", history=history)
    assert abnormal.topic == "REFUND"
    assert abnormal.subtopic == "AFTER_DEPARTURE"
    assert abnormal.is_followup is True
    assert abnormal.conditions["refund_reason"] == "列车晚点"
    assert "列车晚点" in abnormal.resolved_query
    assert "退票" in abnormal.resolved_query

    ordinary = resolve_knowledge_query(
        "不是晚点，是我自己迟到没赶上车", history=history
    )
    assert ordinary.is_followup is True
    assert ordinary.conditions["refund_reason"] == "个人原因误车"
    assert "开车后" in ordinary.resolved_query
    assert "退票" in ordinary.resolved_query


def test_negation_scope_keeps_true_refund_reason_and_requests_clarification() -> None:
    history = [KnowledgeTurn(role="user", content="列车已经开了还能退票吗？")]
    stopped = resolve_knowledge_query("不是晚点，是停运", history=history)
    assert stopped.is_followup is True
    assert stopped.topic == "REFUND"
    assert stopped.subtopic == "AFTER_DEPARTURE"
    assert stopped.conditions["refund_reason"] == "列车停运"
    assert "停运" in stopped.resolved_query
    assert "列车停运" in stopped.explanation[-1] or any(
        "列车停运" in item for item in stopped.explanation
    )

    ordinary = resolve_knowledge_query(
        "不是自然灾害，是我自己迟到", history=history
    )
    assert ordinary.is_followup is True
    assert ordinary.conditions["refund_reason"] == "个人原因误车"
    assert (
        "自然灾害" not in ordinary.resolved_query
        or "不是自然灾害" in ordinary.resolved_query
    )

    unknown = resolve_knowledge_query("不是晚点", history=history)
    assert unknown.is_followup is True
    assert unknown.topic == "REFUND"
    assert unknown.subtopic == "AFTER_DEPARTURE"
    assert "refund_reason" not in unknown.conditions
    assert unknown.conditions.get("policy_topic") == "REFUND"
    assert "开车后" in unknown.resolved_query
    assert "不是晚点" in unknown.resolved_query


def test_topic_change_clears_unrelated_old_conditions_and_explains() -> None:
    history = [
        KnowledgeTurn(role="user", content="学生优惠票怎么买？"),
        KnowledgeTurn(role="user", content="那毕业生呢？"),
    ]
    switched = resolve_knowledge_query("退票费怎么收？", history=history)
    assert switched.topic == "REFUND"
    assert switched.topic_changed is True
    assert switched.is_followup is False
    assert switched.cleared_context
    assert switched.conditions == {"policy_topic": "REFUND"}
    assert "学生" not in switched.resolved_query
    assert all("学生" not in value for value in switched.conditions.values())
    assert any("清除" in item for item in switched.explanation)

    after_refund = resolve_knowledge_query(
        "学生优惠票怎么买？",
        history=[
            KnowledgeTurn(role="user", content="列车已经开了还能退票吗？"),
            KnowledgeTurn(role="user", content="列车晚点了"),
        ],
    )
    assert after_refund.topic == "STUDENT_TICKET"
    assert after_refund.topic_changed is True
    assert after_refund.conditions == {"policy_topic": "STUDENT_TICKET"}
    assert "refund_reason" not in after_refund.conditions
    assert "晚点" not in after_refund.resolved_query

    unrelated = resolve_knowledge_query(
        "量子纠缠是什么？",
        history=[KnowledgeTurn(role="user", content="学生优惠票怎么买？")],
        force_knowledge=True,
    )
    assert unrelated.is_followup is False
    assert unrelated.resolved_query == "量子纠缠是什么？"
    assert unrelated.topic_changed is True
    assert unrelated.cleared_context
