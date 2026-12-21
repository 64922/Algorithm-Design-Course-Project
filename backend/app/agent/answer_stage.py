"""回答生成阶段：普通轮直接流式；知识问答轮先校验引用与支持度再输出安全文本。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.errors import ErrorInfo
from app.agent.model import ChatMessage, ChatModel, TokenUsage
from app.agent.streaming import StreamOutcome, consume_answer_stream
from app.nlp.schemas import ParseResult
from app.rag.qa_contracts import (
    KnowledgeAnswerResult,
    KnowledgeQaContext,
    ProvidedEvidence,
)
from app.rag.qa_service import finalize_knowledge_answer

_PURE_KNOWLEDGE_INTENTS = frozenset({"QUERY_POLICY", "GENERAL_CHAT"})
_DELTA_CHUNK_CHARS = 320


@dataclass
class AnswerStageResult:
    accumulated: list[str] = field(default_factory=list)
    model_name: str | None = None
    usage: TokenUsage | None = None
    failure: ErrorInfo | None = None
    cancelled: bool = False
    final_content: str | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)
    knowledge_snapshot: dict[str, Any] | None = None


def is_pure_knowledge_turn(
    parse_result: ParseResult | None, qa_context: KnowledgeQaContext | None
) -> bool:
    if qa_context is None or parse_result is None:
        return False
    if not qa_context.resolution.is_knowledge:
        return False
    intents = {item.value for item in parse_result.business_intents}
    return bool(intents) and intents <= _PURE_KNOWLEDGE_INTENTS


def knowledge_snapshot(result: KnowledgeAnswerResult) -> dict[str, Any]:
    sufficiency = result.sufficiency
    return {
        "status": result.status,
        "reason_code": result.reason_code,
        "official_lookup_url": result.official_lookup_url,
        "resolution": result.resolution.model_dump(mode="json"),
        "validation": result.validation.model_dump(mode="json"),
        "missing_fields": list(result.missing_fields),
        "sufficiency_level": sufficiency.level if sufficiency is not None else None,
        "conflicts": (
            [
                {
                    "chunk_ids": [str(item) for item in conflict.chunk_ids],
                    "reason": conflict.reason,
                }
                for conflict in sufficiency.conflicts
            ]
            if sufficiency is not None
            else []
        ),
        "citation_count": len(result.citations),
        "evidence_ids": [item.evidence_id for item in result.citations],
    }


async def run_answer_stage(
    *,
    model: ChatModel,
    messages: list[ChatMessage],
    run_id: uuid.UUID,
    cancel_event: asyncio.Event,
    emit_delta: Callable[[str], object],
    strict_context: KnowledgeQaContext | None,
    provided: Sequence[ProvidedEvidence],
    outcome: StreamOutcome | None = None,
) -> AnswerStageResult:
    outcome = outcome or StreamOutcome()
    if strict_context is None:
        await consume_answer_stream(
            model,
            messages,
            run_id=run_id,
            cancel_event=cancel_event,
            emit_delta=emit_delta,
            outcome=outcome,
        )
        return AnswerStageResult(
            accumulated=outcome.accumulated,
            model_name=outcome.model_name,
            usage=outcome.usage,
            failure=outcome.failure,
            cancelled=outcome.cancelled,
        )

    def _suppressed(_text: str) -> None:
        return None

    await consume_answer_stream(
        model,
        messages,
        run_id=run_id,
        cancel_event=cancel_event,
        emit_delta=_suppressed,
        outcome=outcome,
    )
    if outcome.cancelled or outcome.failure is not None:
        return AnswerStageResult(
            accumulated=outcome.accumulated,
            model_name=outcome.model_name,
            usage=outcome.usage,
            failure=outcome.failure,
            cancelled=outcome.cancelled,
        )
    raw_answer = "".join(outcome.accumulated)
    result = finalize_knowledge_answer(raw_answer, strict_context, provided)
    if result.answer:
        for index in range(0, len(result.answer), _DELTA_CHUNK_CHARS):
            emit_delta(result.answer[index : index + _DELTA_CHUNK_CHARS])
    return AnswerStageResult(
        accumulated=outcome.accumulated,
        model_name=outcome.model_name,
        usage=outcome.usage,
        failure=outcome.failure,
        cancelled=outcome.cancelled,
        final_content=result.answer,
        citations=[item.model_dump(mode="json") for item in result.citations],
        knowledge_snapshot=knowledge_snapshot(result),
    )


__all__ = [
    "AnswerStageResult",
    "is_pure_knowledge_turn",
    "knowledge_snapshot",
    "run_answer_stage",
]
