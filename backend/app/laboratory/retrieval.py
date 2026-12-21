"""检索分析只读读取：复用领域快照类型并校验会话 focus 中持久化结果。"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import literal_column, select

from app.conversation.models import AgentRun, Conversation, ConversationState
from app.database.session import Database
from app.laboratory.errors import LaboratoryConversationNotFound, LaboratoryRunNotFound
from app.laboratory.schemas import RetrievalReadResponse
from app.rag.retrieval_analysis import RetrievalAnalysisSnapshot


def _load_snapshot(
    snapshots: dict[str, Any], key: str
) -> tuple[RetrievalAnalysisSnapshot | None, bool]:
    raw = snapshots.get(key)
    if raw is None:
        return None, False
    try:
        snapshot = RetrievalAnalysisSnapshot.model_validate(raw)
    except ValidationError:
        return None, True
    return snapshot.model_copy(update={"run_id": key}), False


def get_conversation_retrieval(
    database: Database,
    conversation_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None = None,
) -> RetrievalReadResponse:
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise LaboratoryConversationNotFound()
        if run_id is not None:
            run = session.get(AgentRun, run_id)
            if run is None or run.conversation_id != conversation_id:
                raise LaboratoryRunNotFound()
        state = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        focus = dict(state.focus) if state is not None and isinstance(state.focus, dict) else {}
        raw_snapshots = focus.get("retrieval_analyses")
        snapshots = raw_snapshots if isinstance(raw_snapshots, dict) else {}
        keys: list[str]
        if run_id is not None:
            keys = [str(run_id)]
        else:
            runs = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.conversation_id == conversation_id)
                    .order_by(AgentRun.started_at.desc(), literal_column("agent_runs.rowid").desc())
                )
            )
            keys = [str(item.id) for item in runs if str(item.id) in snapshots]
    if not keys:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=str(run_id) if run_id is not None else None,
            available=False,
            reason="NO_RETRIEVAL",
            analysis=None,
        )
    key = keys[0]
    snapshot, invalid = _load_snapshot(snapshots, key)
    if invalid:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=key,
            available=False,
            reason="INVALID_SNAPSHOT",
            analysis=None,
        )
    if snapshot is None:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=key,
            available=False,
            reason="NO_RETRIEVAL",
            analysis=None,
        )
    return RetrievalReadResponse(
        conversation_id=str(conversation_id),
        run_id=key,
        available=True,
        reason=None,
        analysis=snapshot,
    )


__all__ = ["get_conversation_retrieval"]
