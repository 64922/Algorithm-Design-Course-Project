"""知识页独立提问应用用例：共享问答补全、只读检索、受控生成与核验。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence

from app.agent.errors import KnowledgeAskUnavailable, ModelFailure
from app.agent.knowledge_qa import generate_knowledge_answer
from app.agent.model import ChatModel
from app.agent.tool_registry import AgentContext, ToolRegistry
from app.rag.qa_contracts import (
    KnowledgeAnswerResult,
    KnowledgeQueryResolution,
    KnowledgeTurn,
)
from app.rag.qa_service import (
    build_qa_context,
    finalize_knowledge_answer,
    prepare_knowledge_question,
    provided_from_evidence,
    should_call_knowledge_model,
)
from app.rag.tool_schemas import (
    SearchRailwayKnowledgeInput,
    SearchRailwayKnowledgeOutput,
)

logger = logging.getLogger("railmind")


class KnowledgeAskUseCase:
    def __init__(self, registry: ToolRegistry, model: ChatModel) -> None:
        self._registry = registry
        self._model = model

    async def ask(
        self,
        question: str,
        history: Sequence[KnowledgeTurn],
        *,
        request_id: str = "",
    ) -> KnowledgeAnswerResult:
        resolution = prepare_knowledge_question(question, history)
        output, error_code, error_message = await self._search(resolution, request_id)
        context = build_qa_context(
            resolution,
            output=output,
            tool_status=(
                None
                if output is not None
                else (
                    "UNAVAILABLE"
                    if error_code == "KNOWLEDGE_TOOL_UNAVAILABLE"
                    else "FAILED"
                )
            ),
            error_code=error_code,
            error_message=error_message,
        )
        provided = provided_from_evidence(context.trusted_evidence)
        if not should_call_knowledge_model(context):
            return finalize_knowledge_answer("", context, provided)
        try:
            raw_answer = await generate_knowledge_answer(
                self._model,
                question=question,
                history=history,
                provided=provided,
                resolution=resolution,
            )
        except ModelFailure as error:
            logger.warning(
                "知识问答模型调用失败 request_id=%s error_code=%s error_type=%s",
                request_id,
                error.info.code,
                "ModelFailure",
            )
            raise KnowledgeAskUnavailable(error.info.message, error.info.code) from error
        return finalize_knowledge_answer(raw_answer, context, provided)

    async def _search(
        self, resolution: KnowledgeQueryResolution, request_id: str
    ) -> tuple[SearchRailwayKnowledgeOutput | None, str | None, str | None]:
        spec = self._registry.spec("search_railway_knowledge")
        if spec is None or not spec.available or spec.handler is None:
            return (
                None,
                "KNOWLEDGE_TOOL_UNAVAILABLE",
                "铁路知识检索能力当前不可用",
            )
        search_input = SearchRailwayKnowledgeInput(
            original_query=resolution.original_query,
            resolved_query=resolution.resolved_query,
            conditions=resolution.conditions or None,
        )
        try:
            raw_output = await asyncio.to_thread(
                spec.handler,
                search_input,
                AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
            )
            return (
                SearchRailwayKnowledgeOutput.model_validate(
                    raw_output.model_dump(mode="json")
                ),
                None,
                None,
            )
        except Exception as error:
            logger.error(
                "知识问答检索异常 request_id=%s error_code=%s error_type=%s",
                request_id,
                "KNOWLEDGE_SEARCH_FAILED",
                type(error).__name__,
            )
            return None, "KNOWLEDGE_SEARCH_FAILED", "铁路知识检索处理失败，请稍后重试"


__all__ = ["KnowledgeAskUseCase"]
