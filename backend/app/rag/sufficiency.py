"""证据充分性判断：无证据、条件冲突与需澄清的固定规则。

规则只针对固定官方语料的已知易混场景（普通退票 vs 异常运输情形）与
无证据结果，不宣称通用语义判断；阈值与规则由后续 #21 题集校准。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.rag.tool_schemas import (
    Evidence,
    EvidenceConflict,
    EvidenceSufficiency,
)

OFFICIAL_LOOKUP_URL = "https://www.12306.cn/"

_REFUND_TERMS = ("退票", "退款", "退票费")
_AFTER_DEPARTURE_PATTERN = re.compile(
    r"(开车后|开车之后|已经开|已开|列车.{0,4}(?:开|发车)了|车.{0,2}开了|错过.{0,4}车|没赶上)"
)
_ABNORMAL_CAUSE_TERMS = (
    "晚点",
    "停运",
    "运行中断",
    "中断",
    "自然灾害",
    "地震",
    "洪水",
    "台风",
    "暴雨",
    "铁路运输企业责任",
    "故障",
    "事故",
)
_ORDINARY_REASON_TERMS = (
    "普通",
    "个人原因",
    "自己迟到",
    "自身原因",
    "非异常",
    "并非晚点",
    "不是晚点",
    "误车",
    "没赶上车",
    "错过车",
    "自行",
)
_PROHIBITION_TERMS = ("不办理退票", "不能退票", "不予退票", "不得退票")
_EXCEPTION_TERMS = ("不收退票费", "退还全部票款", "退还票款", "退还未乘区间票款")


def assess_sufficiency(
    resolved_query: str,
    conditions: dict[str, str],
    items: Sequence[Evidence],
) -> EvidenceSufficiency:
    if not items:
        return EvidenceSufficiency(
            level="NONE",
            sufficient=False,
            requires_clarification=False,
            missing_fields=[],
            reasons=["未检索到足够的官方条款依据，无法核实；请通过铁路12306官方渠道确认。"],
            conflicts=[],
            official_lookup_url=OFFICIAL_LOOKUP_URL,
        )

    query_text = " ".join([resolved_query, *conditions.values()])
    mentions_refund = any(term in query_text for term in _REFUND_TERMS)
    mentions_after_departure = _AFTER_DEPARTURE_PATTERN.search(query_text) is not None
    mentions_abnormal_cause = any(term in query_text for term in _ABNORMAL_CAUSE_TERMS)
    reason_condition = conditions.get("refund_reason", "")
    mentions_ordinary_cause = bool(
        (reason_condition and any(term in reason_condition for term in _ORDINARY_REASON_TERMS))
        or any(term in resolved_query for term in _ORDINARY_REASON_TERMS)
    )

    if (
        mentions_refund
        and mentions_after_departure
        and not mentions_abnormal_cause
        and not mentions_ordinary_cause
    ):
        prohibitions = [
            item
            for item in items
            if any(term in item.content for term in _PROHIBITION_TERMS)
        ]
        exceptions = [
            item for item in items if any(term in item.content for term in _EXCEPTION_TERMS)
        ]
        conflicts: list[EvidenceConflict] = []
        if prohibitions and exceptions:
            prohibition_ids = [item.chunk_id for item in prohibitions]
            exception_ids = [item.chunk_id for item in exceptions]
            pair = next(
                (
                    (prohibition, exception)
                    for prohibition in prohibition_ids
                    for exception in exception_ids
                    if prohibition != exception
                ),
                None,
            )
            if pair is not None:
                conflicts.append(
                    EvidenceConflict(
                        chunk_ids=[pair[0], pair[1]],
                        reason=(
                            "检索到普通退票限制条款与异常运输情形退票规则，"
                            "两类条款适用条件不同，需先确认个案情形"
                        ),
                    )
                )
        reason_text = (
            "列车开车后能否退票取决于是否属于列车晚点、停运、运行中断、"
            "自然灾害或铁路运输企业责任等异常情形；请先补充具体情形后再作答。"
        )
        return EvidenceSufficiency(
            level="CONFLICT" if conflicts else "NEEDS_CLARIFICATION",
            sufficient=False,
            requires_clarification=True,
            missing_fields=["conditions.refund_reason"],
            reasons=[reason_text],
            conflicts=conflicts,
            official_lookup_url=OFFICIAL_LOOKUP_URL,
        )

    reason = (
        "检索到可引用的官方证据；检索排名与相似度不能单独证明问题可回答，"
        "仍需结合个案事实核对条款条件、例外与时效。"
    )
    return EvidenceSufficiency(
        level="SUFFICIENT",
        sufficient=True,
        requires_clarification=False,
        missing_fields=[],
        reasons=[reason],
        conflicts=[],
        official_lookup_url=OFFICIAL_LOOKUP_URL,
    )
