from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc, utc_now
from app.rag import dto
from app.rag.errors import KnowledgeNotFound
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.rag.schema import KNOWLEDGE_CATEGORIES


def _today(now: datetime | None = None) -> date:
    current = to_utc(now) if now is not None else utc_now()
    return current.astimezone(SHANGHAI_TZ).date()


def _availability(document: KnowledgeDocument, today: date) -> tuple[bool, str | None]:
    if not document.enabled:
        return False, document.unavailable_reason or "该文档未启用"
    if document.verified_at is None:
        return False, document.unavailable_reason or "该文档尚未完成人工核验"
    if document.effective_at is not None and today < document.effective_at:
        return False, f"尚未生效（生效日期 {document.effective_at.isoformat()}）"
    if document.expires_at is not None and today > document.expires_at:
        return False, f"已失效（失效日期 {document.expires_at.isoformat()}）"
    return True, None


def _can_expose_chunks(document: KnowledgeDocument) -> bool:
    # 未核验或未启用的文档绝不返回正文；已核验启用但超出日期范围的版本可回读原文。
    return document.enabled and document.verified_at is not None


def _version_order(document: KnowledgeDocument) -> tuple[str, str]:
    return (document.version, document.id.hex)


def _select_representatives(
    documents: Sequence[KnowledgeDocument], today: date
) -> list[tuple[KnowledgeDocument, bool, str | None]]:
    grouped: dict[str, list[KnowledgeDocument]] = {}
    for document in documents:
        grouped.setdefault(document.source_url, []).append(document)

    selected: list[tuple[KnowledgeDocument, bool, str | None]] = []
    for source_url in sorted(grouped):
        ordered = sorted(grouped[source_url], key=_version_order, reverse=True)
        for document in ordered:
            available, reason = _availability(document, today)
            if available:
                selected.append((document, True, None))
                break
        else:
            top = ordered[0]
            _, reason = _availability(top, today)
            selected.append((top, False, reason))
    return selected


def _matches(
    session: Session, document: KnowledgeDocument, needle: str
) -> bool:
    if needle in document.title.casefold():
        return True
    if any(needle in keyword.casefold() for keyword in document.keywords):
        return True
    if not _can_expose_chunks(document):
        return False
    chunks = session.scalars(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    )
    return any(
        needle in chunk.section.casefold() or needle in chunk.content.casefold()
        for chunk in chunks
    )


def _list_item(
    document: KnowledgeDocument, available: bool, reason: str | None
) -> dto.KnowledgeListItem:
    return dto.KnowledgeListItem(
        id=document.id,
        title=document.title,
        publisher=document.publisher,
        category=document.category,
        scope=document.scope,
        version=document.version,
        source_url=document.source_url,
        effective_at=document.effective_at,
        expires_at=document.expires_at,
        verified_at=document.verified_at,
        keywords=tuple(document.keywords),
        available=available,
        unavailable_reason=reason,
    )


def list_knowledge(
    session: Session,
    *,
    category: str | None = None,
    q: str | None = None,
    now: datetime | None = None,
) -> dto.KnowledgeList:
    today = _today(now)
    documents = list(session.scalars(select(KnowledgeDocument)))
    representatives = _select_representatives(documents, today)
    category_order = {name: index for index, name in enumerate(KNOWLEDGE_CATEGORIES)}
    representatives.sort(
        key=lambda item: (
            category_order.get(item[0].category, len(category_order)),
            item[0].title,
            item[0].source_url,
            item[0].version,
        )
    )

    categories = tuple(
        dto.CategorySummary(
            name=name,
            document_count=sum(1 for doc, _, _ in representatives if doc.category == name),
            available_count=sum(
                1 for doc, available, _ in representatives if doc.category == name and available
            ),
        )
        for name in KNOWLEDGE_CATEGORIES
    )

    filtered = representatives
    if category:
        if category not in category_order:
            filtered = []
        else:
            filtered = [item for item in filtered if item[0].category == category]

    needle = (q or "").strip().casefold()
    if needle:
        filtered = [
            item for item in filtered if _matches(session, item[0], needle)
        ]

    items = tuple(_list_item(doc, available, reason) for doc, available, reason in filtered)
    return dto.KnowledgeList(categories=categories, items=items, total=len(items))


def _version_summary(document: KnowledgeDocument, today: date) -> dto.KnowledgeVersion:
    available, reason = _availability(document, today)
    return dto.KnowledgeVersion(
        id=document.id,
        version=document.version,
        enabled=document.enabled,
        available=available,
        verified_at=document.verified_at,
        effective_at=document.effective_at,
        expires_at=document.expires_at,
        unavailable_reason=reason,
    )


def get_knowledge(
    session: Session,
    document_id: uuid.UUID,
    *,
    version: str | None = None,
    now: datetime | None = None,
) -> dto.KnowledgeDetail:
    base = session.get(KnowledgeDocument, document_id)
    if base is None:
        raise KnowledgeNotFound("知识文档不存在")

    document = base
    requested_version = (version or "").strip()
    if requested_version and requested_version != base.version:
        matched = session.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.source_url == base.source_url,
                KnowledgeDocument.version == requested_version,
            )
        ).one_or_none()
        if matched is None:
            raise KnowledgeNotFound("指定版本的知识文档不存在")
        document = matched

    today = _today(now)
    available, reason = _availability(document, today)

    chunks: tuple[dto.KnowledgeChunkRecord, ...] = ()
    if _can_expose_chunks(document):
        rows = list(
            session.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.document_id == document.id)
                .order_by(KnowledgeChunk.position)
            )
        )
        chunks = tuple(
            dto.KnowledgeChunkRecord(
                id=row.id,
                parent_id=row.parent_id,
                section=row.section,
                position=row.position,
                location=row.location,
                content=row.content,
                related_ids=tuple(uuid.UUID(value) for value in row.related_ids),
            )
            for row in rows
        )

    version_rows = list(
        session.scalars(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.source_url == base.source_url)
            .order_by(KnowledgeDocument.version.desc(), KnowledgeDocument.id.desc())
        )
    )
    versions = tuple(_version_summary(item, today) for item in version_rows)

    return dto.KnowledgeDetail(
        id=document.id,
        title=document.title,
        publisher=document.publisher,
        category=document.category,
        scope=document.scope,
        version=document.version,
        source_url=document.source_url,
        effective_at=document.effective_at,
        expires_at=document.expires_at,
        verified_at=document.verified_at,
        keywords=tuple(document.keywords),
        available=available,
        unavailable_reason=reason,
        chunks=chunks,
        versions=versions,
    )
