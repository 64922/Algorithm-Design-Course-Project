"""只读检索诊断：复用生产问题补全与知识检索工具，不写数据库、不触发训练。"""

from __future__ import annotations

import logging
import uuid

from app.agent.tool_registry import AgentContext, ToolRegistry
from app.core.time import utc_now
from app.laboratory.retrieval import snapshot_from_failure, snapshot_from_output
from app.laboratory.schemas import RetrievalAnalysisSnapshot
from app.rag.qa_service import prepare_knowledge_question
from app.rag.tool_schemas import SearchRailwayKnowledgeInput, SearchRailwayKnowledgeOutput

logger = logging.getLogger("railmind")
_KNOWLEDGE_TOOL = "search_railway_knowledge"


def search_knowledge_diagnostic(
    registry: ToolRegistry,
    query: str,
) -> RetrievalAnalysisSnapshot:
    resolution = prepare_knowledge_question(query, [])
    conditions = dict(resolution.conditions)
    now = utc_now().isoformat()

    def _failure(code: str, message: str, retryable: bool) -> RetrievalAnalysisSnapshot:
        return snapshot_from_failure(
            status="UNAVAILABLE" if code == "TOOL_NOT_AVAILABLE" else "FAILED",
            error_code=code,
            error_message=message,
            retryable=retryable,
            original_query=query,
            resolved_query=resolution.resolved_query,
            conditions=conditions,
            queried_at=now,
        )

    spec = registry.spec(_KNOWLEDGE_TOOL)
    if spec is None or not spec.available or spec.handler is None:
        return _failure("TOOL_NOT_AVAILABLE", "知识检索工具当前不可用", False)
    try:
        payload = SearchRailwayKnowledgeInput(
            original_query=query,
            resolved_query=resolution.resolved_query,
            conditions=conditions or None,
        )
        result = spec.handler(
            payload,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
    except Exception as error:
        logger.warning("lab retrieval diagnostic failed error=%s", type(error).__name__)
        return _failure("KNOWLEDGE_SEARCH_FAILED", "知识检索处理失败，请稍后重试", True)
    if not isinstance(result, SearchRailwayKnowledgeOutput):
        return _failure("KNOWLEDGE_SEARCH_FAILED", "知识检索返回格式不合法", True)
    return snapshot_from_output(
        result,
        original_query=query,
        resolved_query=resolution.resolved_query,
    )


__all__ = ["search_knowledge_diagnostic"]
