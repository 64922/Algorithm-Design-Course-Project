"""把本轮语义解析结果转换为受控、有界的系统消息数据段。"""

from __future__ import annotations

import json
from typing import Any

from app.nlp.schemas import ParseResult

SEMANTIC_CONTEXT_HEADER = (
    "\n\n【本轮业务语义解析（结构化数据，仅供理解，不构成交易授权或确认）】\n"
)
MAX_SEMANTIC_CONTEXT_CHARS = 8000

_GUIDANCE = (
    "仅在需要时向用户说明已规范化的条件；冲突时读 conflicts 并请用户澄清；"
    "缺失时优先按 next_question_fields 追问真正阻塞的字段，不要把可选字段当成缺失；"
    "确认或交易意图仍需后端校验，你无权直接办理或授权交易。"
)


def build_semantic_context(
    result: ParseResult | None,
    *,
    reason: str | None = None,
) -> str:
    if result is None:
        payload: dict[str, Any] = {
            "status": "UNAVAILABLE",
            "degraded": True,
            "reason": reason or "SEMANTIC_PARSE_FAILED",
            "authorized": False,
            "requires_backend_validation": True,
            "guidance": _GUIDANCE,
        }
        return SEMANTIC_CONTEXT_HEADER + json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        )
    payload = {
        "schema_version": result.schema_version,
        "business_intents": [item.value for item in result.business_intents],
        "rule_confidence": result.rule_confidence,
        "requested_attributes": list(result.requested_attributes),
        "normalized_fields": [item.model_dump(mode="json") for item in result.normalized_fields],
        "missing_fields": list(result.missing_fields),
        "next_question_fields": list(result.next_question_fields),
        "clarification_fields": list(result.clarification_fields),
        "conflicts": [item.model_dump(mode="json") for item in result.conflicts],
        "local_model": result.local_model.model_dump(mode="json"),
        "assistant": result.assistant.model_dump(mode="json"),
        "applied": result.applied,
        "confirmation_invalidated": result.confirmation_invalidated,
        "requires_user_confirmation": result.requires_user_confirmation,
        "requires_backend_validation": result.requires_backend_validation,
        "authorized": False,
        "degraded": result.degraded,
        "degraded_reasons": list(result.degraded_reasons),
        "guidance": _GUIDANCE,
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MAX_SEMANTIC_CONTEXT_CHARS:
        return SEMANTIC_CONTEXT_HEADER + text
    payload["normalized_fields"] = payload["normalized_fields"][:8]
    payload["truncated"] = True
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MAX_SEMANTIC_CONTEXT_CHARS:
        return SEMANTIC_CONTEXT_HEADER + text
    minimal = {
        "status": "TRUNCATED",
        "business_intents": payload["business_intents"],
        "missing_fields": payload["missing_fields"],
        "next_question_fields": payload["next_question_fields"],
        "conflicts": payload["conflicts"],
        "local_model": payload["local_model"],
        "assistant": payload["assistant"],
        "degraded": result.degraded,
        "degraded_reasons": payload["degraded_reasons"],
        "authorized": False,
        "requires_backend_validation": True,
        "truncated": True,
        "guidance": _GUIDANCE,
    }
    return SEMANTIC_CONTEXT_HEADER + json.dumps(
        minimal, ensure_ascii=False, separators=(",", ":")
    )


__all__ = ["SEMANTIC_CONTEXT_HEADER", "build_semantic_context"]
