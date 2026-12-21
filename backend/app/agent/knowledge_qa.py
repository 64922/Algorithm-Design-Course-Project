"""知识问答的统一模型调用入口：与标准对话路径共用 ChatModel、证据格式与规则。"""

from __future__ import annotations

from collections.abc import Sequence

from app.agent.errors import ModelFailure, error_for
from app.agent.model import SYSTEM_INSTRUCTION, ChatMessage, ChatModel
from app.rag.qa_contracts import (
    KnowledgeQueryResolution,
    KnowledgeTurn,
    ProvidedEvidence,
)
from app.rag.qa_prompt import KNOWLEDGE_SECTION_HEADER, render_knowledge_section


def build_qa_messages(
    question: str,
    history: Sequence[KnowledgeTurn],
    provided: Sequence[ProvidedEvidence],
    resolution: KnowledgeQueryResolution,
) -> list[ChatMessage]:
    system = (
        SYSTEM_INSTRUCTION
        + "\n\n"
        + KNOWLEDGE_SECTION_HEADER
        + "\n"
        + render_knowledge_section(provided, resolution)
    )
    messages = [ChatMessage(role="system", content=system)]
    for turn in history[-12:]:
        content = turn.content.strip()
        if content:
            messages.append(ChatMessage(role=turn.role, content=content))
    messages.append(ChatMessage(role="user", content=question))
    return messages


async def generate_knowledge_answer(
    model: ChatModel,
    *,
    question: str,
    history: Sequence[KnowledgeTurn],
    provided: Sequence[ProvidedEvidence],
    resolution: KnowledgeQueryResolution,
) -> str:
    messages = build_qa_messages(question, history, provided, resolution)
    chunks: list[str] = []
    try:
        async for chunk in model.stream(messages):
            if chunk.text:
                chunks.append(chunk.text)
    except ModelFailure:
        raise
    except Exception as error:
        raise ModelFailure(error_for("DEEPSEEK_UNAVAILABLE")) from error
    return "".join(chunks)


__all__ = ["build_qa_messages", "generate_knowledge_answer"]
