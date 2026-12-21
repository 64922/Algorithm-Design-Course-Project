"""标准执行路径的上下文阶段：预览状态并构建六类来源上下文。"""

from __future__ import annotations

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.agent import repository
from app.agent.tool_state_records import ToolStateRecords, apply_tool_records
from app.conversation.context_builder import (
    ContextBundle,
    ContextMessage,
    ContextRequest,
    KnowledgeEvidence,
    build_context,
)
from app.conversation.state_tracker import evolve_conversation_state
from app.database.session import Database
from app.nlp.schemas import ParseResult

logger = logging.getLogger("railmind")


def build_context_bundle(
    database: Database,
    context: repository.RunContext,
    semantic_result: ParseResult | None,
    knowledge_items: tuple[KnowledgeEvidence, ...],
    tool_records: ToolStateRecords | None = None,
    *,
    knowledge_instruction: str = "",
    max_knowledge_items: int | None = None,
) -> ContextBundle:
    try:
        snapshot = repository.load_state_snapshot(
            database, context.conversation_id
        )
    except SQLAlchemyError as error:
        logger.warning("读取会话状态失败，使用空上下文 error=%s", type(error).__name__)
        snapshot = repository.StateSnapshot({}, {}, None, [], 1)
    try:
        trip_context, confirmed_facts = repository.load_bound_trip(
            database, snapshot
        )
    except SQLAlchemyError as error:
        logger.warning("读取绑定行程失败 error=%s", type(error).__name__)
        trip_context, confirmed_facts = None, {}
    evolution = evolve_conversation_state(
        focus=snapshot.focus,
        slots=snapshot.slots,
        summary=snapshot.summary,
        result_refs=snapshot.result_refs,
        parse_result=semantic_result,
        confirmed_plan=confirmed_facts or None,
    )
    working = evolution.outcome.working_memory
    session = evolution.outcome.session_memory
    if tool_records is not None:
        working, session = apply_tool_records(working, session, tool_records)
    intents = (
        [item.value for item in semantic_result.business_intents]
        if semantic_result is not None
        else []
    )
    messages = [
        ContextMessage(role=message.role, content=message.content)
        for message in context.messages
        if message.role in {"user", "assistant"}
    ]
    request = ContextRequest(
        input_text=context.messages[-1].content if context.messages else "",
        messages=messages,
        working_memory=working,
        session_memory=session,
        summary=snapshot.summary,
        intents=intents,
        requested_attributes=(
            list(semantic_result.requested_attributes)
            if semantic_result is not None
            else []
        ),
        trip=trip_context,
        knowledge_items=list(knowledge_items),
        knowledge_instruction=knowledge_instruction,
        **(
            {"max_knowledge_items": max_knowledge_items}
            if max_knowledge_items is not None
            else {}
        ),
    )
    return build_context(request)
