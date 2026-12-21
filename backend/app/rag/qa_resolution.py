"""铁路知识问题补全：保留原问题、主体、时间与否定，显式上下文补全省略，话题变化清除旧条件。"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.rag.qa_contracts import KnowledgeQueryResolution, KnowledgeTurn
from app.rag.qa_resolution_rules import (
    _ELLIPSIS_RE,
    _FOLLOW_UP_CUE_RE,
    _GREETING_RE,
    _NON_KNOWLEDGE_RE,
    _POLICY_TOPIC_TO_BASE,
    _QUESTION_CUE_RE,
    _REFUND_AFTER_DEPARTURE_RE,
    _TOPIC_LABELS,
    _clean_current,
    _detect_topic,
    _extract_refund_reason,
    _mentions_refund_reason,
    _negation_terms,
    _normalize_standalone,
    _normalize_time_phrase,
    _policy_topic_for,
    _student_follow_up,
    _subject_terms,
    _time_terms,
)


def _resolve_one(
    text: str,
    prior: KnowledgeQueryResolution | None,
    *,
    explicit_intents: Sequence[str],
    policy_topic: str | None,
    force_knowledge: bool,
) -> KnowledgeQueryResolution:
    original = text.strip()
    own_topic, own_subtopic = _detect_topic(original)
    if own_topic is None and policy_topic:
        own_topic = _POLICY_TOPIC_TO_BASE.get(policy_topic)
    current_time = _time_terms(original)
    current_negation = _negation_terms(original)
    current_subjects = _subject_terms(original)
    explanation: list[str] = []

    explicit_policy = "QUERY_POLICY" in set(explicit_intents)
    non_knowledge_request = bool(_NON_KNOWLEDGE_RE.search(original)) and not (
        explicit_policy or own_topic
    )
    if _GREETING_RE.match(original) or non_knowledge_request:
        prior = None

    reason = _extract_refund_reason(original)
    reason_mentioned = _mentions_refund_reason(original)
    ellipsis = bool(_ELLIPSIS_RE.search(original)) or bool(
        re.match(r"^(?:那|那么|还有)", original)
    )
    has_question_cue = bool(_QUESTION_CUE_RE.search(original))
    same_topic_follow_up = bool(
        prior
        and own_topic is not None
        and prior.topic == own_topic
        and (ellipsis or len(original) <= 10)
    )
    prior_after_departure = bool(
        prior is not None
        and prior.topic == "REFUND"
        and prior.subtopic == "AFTER_DEPARTURE"
    )
    reason_follow_up = bool(prior_after_departure and reason_mentioned)
    time_follow_up = bool(
        prior is not None
        and prior.topic in {"REFUND", "CHANGE"}
        and current_time
        and not (own_topic and own_topic != prior.topic)
    )
    short_question_follow_up = bool(
        prior is not None
        and own_topic is None
        and not non_knowledge_request
        and _FOLLOW_UP_CUE_RE.search(original)
    )
    topic_conflict = bool(
        prior is not None
        and own_topic is not None
        and prior.topic is not None
        and own_topic != prior.topic
    )
    follow_up = bool(
        prior is not None
        and not non_knowledge_request
        and not topic_conflict
        and (
            same_topic_follow_up
            or reason_follow_up
            or time_follow_up
            or short_question_follow_up
            or (ellipsis and prior.topic is not None)
        )
    )

    if follow_up and prior is not None:
        topic = own_topic or prior.topic
        subtopic = own_subtopic or (
            prior.subtopic if prior.topic == topic else None
        )
        if topic == "REFUND" and _REFUND_AFTER_DEPARTURE_RE.search(original):
            subtopic = "AFTER_DEPARTURE"
        topic_label = _TOPIC_LABELS.get(topic or "", None)
        conditions: dict[str, str] = {}
        policy_value = _policy_topic_for(topic, f"{prior.resolved_query} {original}")
        if policy_value:
            conditions["policy_topic"] = policy_value
        resolved = ""
        if topic == "STUDENT_TICKET":
            resolved = _student_follow_up(original)
        elif topic == "REFUND" and reason is not None:
            kind, canonical = reason
            conditions["refund_reason"] = canonical
            if kind == "ABNORMAL":
                resolved = f"{canonical}导致未乘车怎么退票"
            else:
                resolved = "车票发站开车后哪些情况不办理退票"
            explanation.append(f"结合上一问补充个案条件：{canonical}")
        elif topic == "REFUND" and reason_mentioned:
            clean_negation = _clean_current(original)
            resolved = f"{prior.resolved_query} {clean_negation}".strip()
            explanation.append("用户否定了部分异常原因但尚未说明具体情形，继续核对开车后退票条件")
        elif topic == "REFUND" and re.search(
            r"提前\s*[零一二两三四五六七八九十\d]+\s*(?:天|日)", original
        ):
            resolved = _normalize_time_phrase(original)
        else:
            current_clean = _clean_current(original)
            if topic == "CHANGE" and current_clean and re.search(r"改签", prior.resolved_query):
                resolved = f"{prior.resolved_query} {current_clean}".strip()
            elif topic == "REFUND" and current_clean:
                resolved = f"{prior.resolved_query} {current_clean}".strip()
            else:
                resolved = f"{prior.resolved_query} {current_clean}".strip()
        if topic == "REFUND" and "refund_reason" not in conditions and reason is None:
            if prior.conditions.get("refund_reason") and not re.search(
                r"提前|开车前|48|24|8天", original
            ):
                conditions["refund_reason"] = prior.conditions["refund_reason"]
        time_terms = current_time or list(prior.time_terms)
        negation = current_negation or list(prior.negation)
        subject_terms = current_subjects or list(prior.subject_terms)
        carried = [f"延续上一问主题：{prior.topic_label or prior.topic}"]
        if prior.resolved_query:
            carried.append(f"上一问：{prior.resolved_query[:80]}")
        explanation.insert(0, f"结合上一问「{prior.original_query[:60]}」补全省略")
        for term in negation:
            if term not in resolved:
                # 否定词必须保留；若模板未显式包含则以原问题前缀兜底。
                resolved = f"{original} {resolved}"
                break
        explanation.extend(carried)
        for term in time_terms:
            if term not in resolved and term in original:
                resolved = f"{resolved} {term}".strip()
        explanation.append("保留原问题、主体、时间与否定，不编造未知事实")
        return KnowledgeQueryResolution(
            original_query=original,
            resolved_query=resolved,
            topic=topic,
            topic_label=topic_label,
            subtopic=subtopic,
            conditions=conditions,
            subject_terms=subject_terms,
            negation=negation,
            time_terms=time_terms,
            followed_from=prior.original_query,
            carried_context=carried,
            topic_changed=False,
            cleared_context=[],
            is_followup=True,
            is_knowledge=True,
            explanation=explanation,
        )

    topic = own_topic
    subtopic = own_subtopic
    if topic == "REFUND" and _REFUND_AFTER_DEPARTURE_RE.search(original):
        subtopic = "AFTER_DEPARTURE"
    topic_label = _TOPIC_LABELS.get(topic or "", None)
    resolved = _normalize_standalone(original, topic)
    conditions = {}
    policy_value = policy_topic or _policy_topic_for(topic, original)
    if policy_value:
        conditions["policy_topic"] = policy_value
    if topic == "REFUND" and reason is not None:
        kind, canonical = reason
        if kind == "ABNORMAL":
            conditions["refund_reason"] = canonical
        elif _REFUND_AFTER_DEPARTURE_RE.search(original) or subtopic == "AFTER_DEPARTURE":
            conditions["refund_reason"] = canonical
    topic_changed = bool(
        prior is not None
        and prior.topic is not None
        and prior.topic != topic
    )
    cleared_context: list[str] = []
    if prior is not None and (topic_changed or (prior.conditions and not follow_up)):
        cleared_context.append(
            f"已清除上一问的无关上下文：{prior.topic_label or prior.topic or '未知主题'}"
        )
        if prior.conditions:
            keys = "、".join(sorted(prior.conditions))
            cleared_context.append(f"已清除旧条件：{keys}")
        explanation.append(
            f"主题由「{prior.topic_label or prior.topic}」切换为「{topic_label or '未识别'}」，"
            "已清除无关旧条件"
            if topic_changed
            else "当前为独立新问题，已清除旧条件"
        )
    negation = current_negation
    time_terms = current_time
    explanation.append(f"保留用户原问题：{original[:80]}")
    if negation:
        explanation.append(f"保留否定词：{'、'.join(negation)}")
    if time_terms:
        explanation.append(f"保留时间条件：{'、'.join(time_terms)}")
    if current_subjects:
        explanation.append(f"保留主体：{'、'.join(current_subjects[:4])}")
    if conditions:
        explanation.append(
            "提取检索条件："
            + "，".join(f"{key}={value}" for key, value in sorted(conditions.items()))
        )
    is_knowledge = bool(
        force_knowledge
        or explicit_policy
        or (topic is not None and (has_question_cue or force_knowledge))
        or (
            topic is not None
            and re.search(r"规定|规则|政策|怎么|如何|哪些|条件|标准", original) is not None
        )
    )
    return KnowledgeQueryResolution(
        original_query=original,
        resolved_query=resolved,
        topic=topic,
        topic_label=topic_label,
        subtopic=subtopic,
        conditions=conditions,
        subject_terms=current_subjects,
        negation=negation,
        time_terms=time_terms,
        followed_from=None,
        carried_context=[],
        topic_changed=topic_changed,
        cleared_context=cleared_context,
        is_followup=False,
        is_knowledge=is_knowledge,
        explanation=explanation,
    )


def resolve_knowledge_query(
    question: str,
    *,
    history: Sequence[KnowledgeTurn] = (),
    explicit_intents: Sequence[str] = (),
    policy_topic: str | None = None,
    force_knowledge: bool = False,
) -> KnowledgeQueryResolution:
    if not isinstance(question, str) or not question.strip():
        raise ValueError("问题不能为空")
    prior: KnowledgeQueryResolution | None = None
    for turn in history:
        if turn.role != "user":
            continue
        if not turn.content.strip():
            continue
        candidate = _resolve_one(
            turn.content,
            prior,
            explicit_intents=(),
            policy_topic=None,
            force_knowledge=False,
        )
        prior = candidate if candidate.is_knowledge else None
    return _resolve_one(
        question,
        prior,
        explicit_intents=explicit_intents,
        policy_topic=policy_topic,
        force_knowledge=force_knowledge,
    )


__all__ = ["KnowledgeTurn", "resolve_knowledge_query"]
