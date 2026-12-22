"""执行收尾与消息持久化辅助：保留统一消息/引用/知识问答快照写入顺序。"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from app.agent import repository
from app.agent.semantic_stage import semantic_focus_snapshot
from app.agent.state import RunGone
from app.agent.streaming import task_payload
from app.agent.tool_state_records import ToolStateRecords
from app.nlp.schemas import ParseResult
from app.rag.retrieval_analysis import RetrievalAnalysisSnapshot

if TYPE_CHECKING:
    from app.agent.manager import RunManager


async def finish_cancelled(
    manager: RunManager,
    run_id: uuid.UUID,
    content: str,
    token_usage: dict[str, object] | None,
    semantic_result: ParseResult | None = None,
    citations: list[object] | None = None,
    tool_records: ToolStateRecords | None = None,
) -> None:
    if tool_records is not None:
        repository.apply_tool_state_records(manager.database, run_id, tool_records)
    manager._emit(run_id, "task.cancelled", task_payload())
    assistant_id = await persist_and_complete(
        manager,
        run_id,
        content,
        status="CANCELLED",
        semantic_result=semantic_result,
        citations=citations,
    )
    payload: dict[str, Any] = {"status": "CANCELLED"}
    if assistant_id is not None:
        payload["assistant_message_id"] = assistant_id
    manager._emit_terminal(
        run_id,
        "run.cancelled",
        payload,
        status="CANCELLED",
        error_code=None,
        token_usage=token_usage,
    )


async def persist_and_complete(
    manager: RunManager,
    run_id: uuid.UUID,
    content: str,
    *,
    status: str,
    semantic_result: ParseResult | None = None,
    summary_update: str | None = None,
    tool_records: ToolStateRecords | None = None,
    summary_cursor: int | None = None,
    citations: list[object] | None = None,
    knowledge_snapshot: dict[str, object] | None = None,
    retrieval_snapshot: RetrievalAnalysisSnapshot | None = None,
) -> str | None:
    if not content.strip():
        return None
    snapshot: dict[str, object] | None = None
    if semantic_result is not None and status in {"COMPLETED", "CANCELLED"}:
        snapshot = semantic_focus_snapshot(
            run_id, repository.assistant_message_id(run_id), semantic_result
        )
    saved_citations = list(citations or [])
    persisted_id = repository.persist_assistant_message(
        manager.database,
        run_id,
        content=content,
        status=status,
        citations=saved_citations,
        semantic_snapshot=snapshot,
        parse_result=semantic_result,
        track_state=status == "COMPLETED",
        summary_update=summary_update if status == "COMPLETED" else None,
        tool_records=tool_records if status == "COMPLETED" else None,
        summary_cursor=summary_cursor if status == "COMPLETED" else None,
        knowledge_snapshot=knowledge_snapshot if status == "COMPLETED" else None,
        retrieval_snapshot=retrieval_snapshot if status == "COMPLETED" else None,
    )
    if persisted_id is None:
        raise RunGone()
    payload: dict[str, Any] = {
        "message_id": str(persisted_id),
        "citations": saved_citations,
        "status": status,
    }
    manager._emit(run_id, "message.completed", payload)
    return str(persisted_id)


__all__ = ["finish_cancelled", "persist_and_complete"]
