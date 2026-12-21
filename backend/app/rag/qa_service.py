"""共享知识问答用例：问题补全、只读检索、证据隔离、受控生成与引用/支持度核验。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.rag.qa_contracts import (
    OFFICIAL_LOOKUP_URL,
    CitationExistenceCheck,
    ConclusionSupportCheck,
    KnowledgeAnswerResult,
    KnowledgeQaContext,
    KnowledgeQueryResolution,
    KnowledgeTurn,
    KnowledgeValidationReport,
    ProvidedEvidence,
)
from app.rag.qa_resolution import resolve_knowledge_query
from app.rag.qa_validation import (
    filter_trusted_evidence,
    validate_generated_answer,
)
from app.rag.tool_schemas import SearchRailwayKnowledgeOutput

MAX_PROVIDED_EVIDENCE = 7


def build_qa_context(
    resolution: KnowledgeQueryResolution,
    *,
    output: SearchRailwayKnowledgeOutput | None = None,
    tool_status: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> KnowledgeQaContext:
    evidence = list(output.data.items) if output is not None and output.data is not None else []
    trusted, suspicious_ids = filter_trusted_evidence(evidence)
    status = tool_status or (
        output.status.value if output is not None else ("UNAVAILABLE" if error_code else "FAILED")
    )
    if output is not None and output.error is not None:
        error_code = error_code or output.error.code
        error_message = error_message or output.error.message
    return KnowledgeQaContext(
        resolution=resolution,
        tool_status=status,
        output=output,
        error_code=error_code,
        error_message=error_message,
        trusted_evidence=tuple(trusted[:MAX_PROVIDED_EVIDENCE]),
        suspicious_evidence_ids=tuple(suspicious_ids),
    )


def provided_from_evidence(evidence: Sequence[object]) -> list[ProvidedEvidence]:
    from app.rag.tool_schemas import Evidence

    provided: list[ProvidedEvidence] = []
    for index, item in enumerate(evidence[:MAX_PROVIDED_EVIDENCE], start=1):
        if isinstance(item, Evidence):
            provided.append(ProvidedEvidence(evidence_id=f"E{index}", evidence=item))
    return provided


def _deterministic_report(
    provided: Sequence[ProvidedEvidence], reason_code: str | None
) -> KnowledgeValidationReport:
    return KnowledgeValidationReport(
        citation_existence=CitationExistenceCheck(
            checked=False,
            valid=False,
            referenced_ids=[],
            invalid_ids=[],
            provided_ids=[item.evidence_id for item in provided],
        ),
        conclusion_support=ConclusionSupportCheck(
            checked=False,
            supported=False,
            violations=[],
            numbers_checked=[],
        ),
        blocked_reasons=[reason_code] if reason_code else [],
    )


def _official_hint() -> str:
    return (
        f"请通过铁路12306官方渠道（[铁路12306官网]({OFFICIAL_LOOKUP_URL})）核实，"
        "或补充具体信息后重新提问。"
    )


def _clarification_answer(
    missing_fields: Sequence[str], *, conflict: bool
) -> str:
    if "conditions.refund_reason" in missing_fields:
        prefix = (
            "检索到的普通退票限制条款与异常运输情形条款适用条件不同，"
            if conflict
            else ""
        )
        return (
            f"{prefix}列车开车后能否退票取决于具体情形：普通情况（如个人原因误车）"
            "下车票发站开车后不办理退票；如属于列车晚点、停运、运行中断、自然灾害或"
            "铁路运输企业责任等异常情形，则按规定办理退票并可能不收退票费。"
            "请先补充具体情形（例如列车是否晚点/停运，或是否个人原因误车），"
            "再为您核对对应条款。" + _official_hint()
        )
    fields = "、".join(missing_fields) if missing_fields else "个案条件"
    prefix = "检索到适用条件不同的条款，暂不能给出确定结论。" if conflict else ""
    return f"{prefix}为准确核实该规定，请补充：{fields}。" + _official_hint()


def _blocked_answer(reason_code: str) -> str:
    if reason_code == "INVALID_CITATION":
        return (
            "模型回答引用了当轮证据之外的编号，未通过引用核验，无法展示该结论。"
            + _official_hint()
        )
    if reason_code == "UNSAFE_SOURCE":
        return (
            "检索到的资料包含疑似指令或越权内容，已作为不可信数据隔离，"
            "不能作为答复依据。" + _official_hint()
        )
    if reason_code == "UNAUTHORIZED_ACTION":
        return (
            "知识问答只读，不能调用工具、创建订单或修改计划；"
            "该回答涉及越权操作声明，未展示。"
            + _official_hint()
        )
    if reason_code == "UNSUPPORTED_NUMBER":
        return (
            "模型回答中的费率或数字未能由引用原文支持，未通过依据核验，无法展示该结论。"
            + _official_hint()
        )
    return (
        "模型回答的关键结论未能由引用原文支持，未通过依据核验，无法展示该结论。"
        + _official_hint()
    )


def _blocked_reason_from_validation(report: KnowledgeValidationReport) -> str:
    if "INVALID_CITATION" in report.blocked_reasons:
        return "INVALID_CITATION"
    codes = [item.code for item in report.conclusion_support.violations]
    for code in (
        "UNAUTHORIZED_ACTION",
        "UNSUPPORTED_NUMBER",
        "POLARITY_MISMATCH",
        "UNCITED_CLAIM",
        "UNSUPPORTED_CLAIM",
        "NO_CITATION",
    ):
        if code in codes:
            return code
    return "UNSUPPORTED_CONCLUSION"


def should_call_knowledge_model(context: KnowledgeQaContext) -> bool:
    if context.tool_status != "SUCCESS":
        return False
    if context.output is None or context.output.data is None:
        return False
    if not context.trusted_evidence:
        return False
    return context.output.data.sufficiency.sufficient


def finalize_knowledge_answer(
    raw_answer: str,
    context: KnowledgeQaContext,
    provided: Sequence[ProvidedEvidence] | None = None,
) -> KnowledgeAnswerResult:
    resolved_provided = (
        list(provided)
        if provided is not None
        else provided_from_evidence(context.trusted_evidence)
    )
    sufficiency = (
        context.output.data.sufficiency
        if context.output is not None and context.output.data is not None
        else None
    )
    missing_fields = (
        list(sufficiency.missing_fields)
        if sufficiency is not None
        else list(context.output.missing_fields if context.output is not None else [])
    )
    base = {
        "resolution": context.resolution,
        "official_lookup_url": OFFICIAL_LOOKUP_URL,
        "sufficiency": sufficiency,
        "missing_fields": missing_fields,
    }

    if context.tool_status == "UNAVAILABLE":
        reason = context.error_code or "KNOWLEDGE_UNAVAILABLE"
        return KnowledgeAnswerResult(
            answer="铁路知识索引或知识库当前不可用，无法核实该规定。" + _official_hint(),
            citations=[],
            status="UNAVAILABLE",
            reason_code=reason,
            validation=_deterministic_report(resolved_provided, reason),
            **base,
        )
    if context.tool_status in {"FAILED", "CONFLICT"}:
        reason = context.error_code or "KNOWLEDGE_SEARCH_FAILED"
        return KnowledgeAnswerResult(
            answer="铁路知识检索处理失败，暂时无法核实该规定。" + _official_hint(),
            citations=[],
            status="FAILED",
            reason_code=reason,
            validation=_deterministic_report(resolved_provided, reason),
            **base,
        )

    if sufficiency is not None and sufficiency.requires_clarification:
        conflict = sufficiency.level == "CONFLICT"
        status = "CONFLICT" if conflict else "NEEDS_CLARIFICATION"
        reason = (
            "REFUND_REASON_REQUIRED"
            if "conditions.refund_reason" in missing_fields
            else "CLARIFICATION_REQUIRED"
        )
        return KnowledgeAnswerResult(
            answer=_clarification_answer(missing_fields, conflict=conflict),
            citations=[],
            status=status,
            reason_code=reason,
            validation=_deterministic_report(resolved_provided, reason),
            **base,
        )

    if context.suspicious_evidence_ids and not context.trusted_evidence:
        return KnowledgeAnswerResult(
            answer=_blocked_answer("UNSAFE_SOURCE"),
            citations=[],
            status="BLOCKED",
            reason_code="UNSAFE_SOURCE",
            validation=_deterministic_report(resolved_provided, "UNSAFE_SOURCE"),
            **base,
        )

    if (
        context.output is None
        or context.output.data is None
        or context.tool_status == "NO_RESULT"
        or not context.output.data.items
    ):
        return KnowledgeAnswerResult(
            answer=(
                "当前已核验资料中未找到足够依据，无法给出确定答复。"
                + _official_hint()
            ),
            citations=[],
            status="NO_EVIDENCE",
            reason_code=None,
            validation=_deterministic_report(resolved_provided, None),
            **base,
        )

    if not context.trusted_evidence:
        return KnowledgeAnswerResult(
            answer=_blocked_answer("UNSAFE_SOURCE"),
            citations=[],
            status="BLOCKED",
            reason_code="UNSAFE_SOURCE",
            validation=_deterministic_report(resolved_provided, "UNSAFE_SOURCE"),
            **base,
        )

    validation = validate_generated_answer(raw_answer or "", resolved_provided)
    report = validation.report()
    if not (raw_answer or "").strip():
        reason = "EMPTY_MODEL_RESPONSE"
        return KnowledgeAnswerResult(
            answer="模型未返回有效答复，请稍后重试。" + _official_hint(),
            citations=[],
            status="FAILED",
            reason_code=reason,
            validation=_deterministic_report(resolved_provided, reason),
            **base,
        )
    if validation.valid and validation.normalized_answer is not None:
        return KnowledgeAnswerResult(
            answer=validation.normalized_answer,
            citations=validation.citations,
            status="ANSWERED",
            reason_code=None,
            validation=report,
            **base,
        )
    reason = _blocked_reason_from_validation(report)
    return KnowledgeAnswerResult(
        answer=_blocked_answer(reason),
        citations=[],
        status="BLOCKED",
        reason_code=reason,
        validation=report,
        **base,
    )


def prepare_knowledge_question(
    question: str, history: Sequence[KnowledgeTurn]
) -> KnowledgeQueryResolution:
    return resolve_knowledge_query(question, history=history, force_knowledge=True)


def knowledge_qa_context_from_terminal(
    resolution: KnowledgeQueryResolution,
    *,
    output: SearchRailwayKnowledgeOutput | None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> KnowledgeQaContext:
    status = (
        output.status.value
        if output is not None
        else ("UNAVAILABLE" if error_code and "UNAVAILABLE" in error_code else "FAILED")
    )
    return build_qa_context(
        resolution,
        output=output,
        tool_status=status,
        error_code=error_code,
        error_message=error_message,
    )


def provided_lookup(provided: Sequence[ProvidedEvidence]) -> Mapping[str, ProvidedEvidence]:
    return {item.evidence_id: item for item in provided}


__all__ = [
    "MAX_PROVIDED_EVIDENCE",
    "build_qa_context",
    "finalize_knowledge_answer",
    "knowledge_qa_context_from_terminal",
    "prepare_knowledge_question",
    "provided_from_evidence",
    "provided_lookup",
    "should_call_knowledge_model",
]
