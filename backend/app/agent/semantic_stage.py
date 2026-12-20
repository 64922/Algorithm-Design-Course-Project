from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from app.agent import repository
from app.agent.state import RunState
from app.nlp.context import build_semantic_context
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService

logger = logging.getLogger("railmind")

MAX_SEMANTIC_FOCUS_CHARS = 16000
MAX_FOCUS_RAW_TEXT_CHARS = 1000
MAX_FOCUS_FIELDS = 16


@dataclass(frozen=True)
class SemanticStageOutcome:
    suffix: str
    cancelled: bool
    result: ParseResult | None


async def execute_semantic_stage(
    service: SemanticService | None,
    run_id: uuid.UUID,
    context: repository.RunContext,
    state: RunState,
) -> SemanticStageOutcome:
    """在回答生成前执行第二层语义解析；异常降级，取消不阻塞。"""
    if service is None:
        return SemanticStageOutcome("", False, None)
    content = context.messages[-1].content if context.messages else ""
    parse_task = asyncio.create_task(
        service.parse(
            content,
            session_time=context.created_at,
            revision=context.state_revision,
        )
    )
    cancel_task = asyncio.create_task(state.cancel_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {parse_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_task in done and cancel_task.result():
            parse_task.cancel()
            await asyncio.gather(parse_task, return_exceptions=True)
            return SemanticStageOutcome("", True, None)
        cancel_task.cancel()
        await asyncio.gather(cancel_task, return_exceptions=True)
        try:
            result = await parse_task
        except asyncio.CancelledError:
            return SemanticStageOutcome("", state.cancel_event.is_set(), None)
        except Exception as error:
            logger.warning(
                "语义解析异常 run_id=%s error=%s", run_id, type(error).__name__
            )
            return SemanticStageOutcome(
                build_semantic_context(None, reason="SEMANTIC_PARSE_FAILED"),
                False,
                None,
            )
        try:
            suffix = build_semantic_context(result)
        except Exception as error:
            logger.warning(
                "语义上下文构建异常 run_id=%s error=%s", run_id, type(error).__name__
            )
            suffix = build_semantic_context(None, reason="SEMANTIC_CONTEXT_FAILED")
        return SemanticStageOutcome(suffix, False, result)
    except asyncio.CancelledError:
        parse_task.cancel()
        cancel_task.cancel()
        await asyncio.gather(parse_task, cancel_task, return_exceptions=True)
        raise


def _size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def semantic_focus_snapshot(
    run_id: uuid.UUID,
    message_id: uuid.UUID,
    result: ParseResult,
) -> dict[str, Any]:
    """构建有界的最近语义解析快照，保留原文、字段、目标与降级信息。"""
    parsed = result.model_dump(mode="json")
    raw_text = parsed.get("raw_text")
    if isinstance(raw_text, str) and len(raw_text) > MAX_FOCUS_RAW_TEXT_CHARS:
        parsed["raw_text"] = raw_text[:MAX_FOCUS_RAW_TEXT_CHARS]
        parsed["raw_text_truncated"] = True
    snapshot: dict[str, Any] = {
        "run_id": str(run_id),
        "message_id": str(message_id),
        "parse_result": parsed,
    }
    if _size(snapshot) <= MAX_SEMANTIC_FOCUS_CHARS:
        return snapshot
    for limit in (12, 8, 4, 0):
        for key in ("normalized_fields", "state_updates"):
            value = parsed.get(key)
            if isinstance(value, list) and len(value) > limit:
                parsed[key] = value[:limit]
        parsed["fields_truncated"] = True
        if _size(snapshot) <= MAX_SEMANTIC_FOCUS_CHARS:
            return snapshot
    if isinstance(parsed.get("raw_text"), str):
        parsed["raw_text"] = parsed["raw_text"][:200]
        parsed["raw_text_truncated"] = True
    supervisor = parsed.get("supervisor")
    if isinstance(supervisor, dict):
        entities = supervisor.get("entities")
        if _size(snapshot) > MAX_SEMANTIC_FOCUS_CHARS and isinstance(entities, list):
            entities = entities[:4]
            for entity in entities:
                if isinstance(entity, dict) and isinstance(entity.get("text"), str):
                    entity["text"] = entity["text"][:100]
            supervisor["entities"] = entities
            parsed["truncated"] = True
        if _size(snapshot) > MAX_SEMANTIC_FOCUS_CHARS:
            supervisor["entities"] = []
            supervisor["probabilities"] = {}
            supervisor["thresholds"] = {}
            parsed["truncated"] = True
    if _size(snapshot) > MAX_SEMANTIC_FOCUS_CHARS:
        parsed["raw_text"] = ""
        parsed["normalized_fields"] = []
        parsed["state_updates"] = []
        parsed["raw_text_truncated"] = True
    return snapshot


__all__ = [
    "MAX_SEMANTIC_FOCUS_CHARS",
    "SemanticStageOutcome",
    "execute_semantic_stage",
    "semantic_focus_snapshot",
]
