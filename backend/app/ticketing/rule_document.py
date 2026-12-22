"""已核验知识文档片段的共享校验：退票规则与改签规则共用的运行时绑定。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc
from app.rag.models import KnowledgeChunk, KnowledgeDocument


@dataclass(frozen=True)
class VerifiedRuleDocumentSpec:
    topic: str
    source_url: str
    title: str
    version: str
    chunk_position: int
    section_prefix: str
    chunk_sha256: str


@dataclass(frozen=True)
class RuleDocumentCheck:
    ok: bool
    message: str | None = None


def _failed(topic: str, detail: str) -> RuleDocumentCheck:
    return RuleDocumentCheck(
        ok=False,
        message=f"{topic}费率规则{detail}，无法给出确定金额",
    )


def verify_verified_rule_document(
    session: Session,
    now: datetime,
    spec: VerifiedRuleDocumentSpec,
) -> RuleDocumentCheck:
    """核对数据库中的官方文档版本、启用/核验状态与片段内容哈希。"""

    local_date: date = to_utc(now).astimezone(SHANGHAI_TZ).date()
    document = session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.source_url == spec.source_url,
            KnowledgeDocument.version == spec.version,
        )
    )
    if document is None:
        return _failed(
            spec.topic,
            f"版本未导入或未核验（未找到已核验的《{spec.title}》版本）",
        )
    if not document.enabled or document.unavailable_reason:
        return _failed(spec.topic, "版本当前不可用或未启用")
    if document.verified_at is None or document.verified_at > local_date:
        return _failed(spec.topic, "版本尚未完成核验")
    if document.effective_at is not None and document.effective_at > local_date:
        return _failed(spec.topic, "版本尚未生效")
    if document.expires_at is not None and document.expires_at < local_date:
        return _failed(spec.topic, "版本已失效")
    if document.title != spec.title:
        return _failed(spec.topic, "来源标题与已核验版本不一致")
    chunk = session.scalar(
        select(KnowledgeChunk).where(
            KnowledgeChunk.document_id == document.id,
            KnowledgeChunk.position == spec.chunk_position,
        )
    )
    if chunk is None:
        return _failed(spec.topic, "原文片段缺失")
    if not chunk.section.startswith(spec.section_prefix):
        return _failed(spec.topic, "原文定位与已核验版本不一致")
    digest = hashlib.sha256(chunk.content.encode("utf-8")).hexdigest()
    if digest != spec.chunk_sha256:
        return _failed(spec.topic, "原文内容与已核验版本不一致")
    return RuleDocumentCheck(ok=True)


__all__ = [
    "RuleDocumentCheck",
    "VerifiedRuleDocumentSpec",
    "verify_verified_rule_document",
]
