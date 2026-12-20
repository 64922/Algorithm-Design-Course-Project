"""官方铁路知识清单幂等导入与版本冲突保护。

清单固定放在仓库 ``data/knowledge/catalog.json``，每篇文档的片段放在
``data/knowledge/documents/*.json``。导入以 ``(source_url, version)`` 为版本键，
内容哈希不同则拒绝覆盖；同一文档在一个数据库事务内写入，失败回滚并保留原版本。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.session import Database
from app.rag.errors import KnowledgeImportError, KnowledgeValidationError
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.rag.schema import (
    DEFAULT_SOURCE_DIR,
    KNOWLEDGE_CATEGORIES,
    KNOWLEDGE_NAMESPACE,
    CatalogHeader,
    ChunkFile,
    ChunkInput,
    DocumentImportResult,
    DocumentMeta,
    ImportStatus,
    ImportSummary,
    PreparedDocument,
    chunk_id_for,
    compute_content_hash,
    document_id_for,
    prepare_document,
    render_chunk_content,
    render_table,
    validation_error_message,
)

__all__ = [
    "DEFAULT_SOURCE_DIR",
    "KNOWLEDGE_CATEGORIES",
    "KNOWLEDGE_NAMESPACE",
    "CatalogHeader",
    "ChunkFile",
    "ChunkInput",
    "DocumentImportResult",
    "DocumentMeta",
    "ImportStatus",
    "ImportSummary",
    "PreparedDocument",
    "chunk_id_for",
    "compute_content_hash",
    "document_id_for",
    "import_knowledge",
    "prepare_document",
    "render_chunk_content",
    "render_table",
    "validation_error_message",
]


def _load_chunks(source_dir: Path, meta: DocumentMeta) -> list[ChunkInput]:
    if meta.file is None:
        return []
    root = source_dir.resolve()
    path = (root / meta.file).resolve()
    if not path.is_relative_to(root):
        raise KnowledgeValidationError("文档文件必须是资料目录内的相对路径")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise KnowledgeValidationError(f"无法读取文档片段文件：{meta.file}") from error
    except json.JSONDecodeError as error:
        raise KnowledgeValidationError(f"文档片段文件不是合法 JSON：{meta.file}") from error
    try:
        return ChunkFile.model_validate(raw).chunks
    except ValidationError as error:
        raise KnowledgeValidationError(
            f"文档片段格式不合法：{validation_error_message(error)}"
        ) from error


def _chunk_depth(chunk: ChunkInput, by_key: dict[str, ChunkInput]) -> int:
    depth = 0
    current = chunk
    while current.parent_key is not None:
        depth += 1
        current = by_key[current.parent_key]
    return depth


def _insert_document(session: Session, prepared: PreparedDocument) -> None:
    meta = prepared.meta
    document = KnowledgeDocument(
        id=prepared.document_id,
        source_url=meta.source_url,
        title=meta.title,
        publisher=meta.publisher,
        scope=meta.scope,
        version=meta.version,
        effective_at=meta.effective_at,
        expires_at=meta.expires_at,
        verified_at=meta.verified_at,
        category=meta.category,
        keywords=list(meta.keywords),
        content_hash=prepared.content_hash,
        enabled=meta.enabled,
        unavailable_reason=meta.unavailable_reason,
    )
    session.add(document)
    session.flush()

    by_key = {chunk.key: chunk for chunk in prepared.chunks}
    key_to_id = {
        chunk.key: chunk_id_for(prepared.document_id, chunk.position)
        for chunk in prepared.chunks
    }
    ordered = sorted(
        prepared.chunks, key=lambda item: (_chunk_depth(item, by_key), item.position)
    )
    for chunk in ordered:
        related_ids = [str(key_to_id[key]) for key in dict.fromkeys(chunk.related_keys)]
        session.add(
            KnowledgeChunk(
                id=key_to_id[chunk.key],
                document_id=prepared.document_id,
                parent_id=(
                    key_to_id[chunk.parent_key] if chunk.parent_key is not None else None
                ),
                section=chunk.section,
                position=chunk.position,
                content=render_chunk_content(chunk),
                related_ids=related_ids,
                location=chunk.location,
            )
        )
        session.flush()


def _raw_hint(raw: object, key: str) -> str | None:
    if not isinstance(raw, dict):
        return None
    data = cast(dict[object, object], raw)
    value = data.get(key)
    if isinstance(value, (str, int)):
        return str(value)
    return None


def _summary(results: Sequence[DocumentImportResult]) -> ImportSummary:
    return ImportSummary(
        results=tuple(results),
        documents_inserted=sum(1 for item in results if item.status == "inserted"),
        documents_unchanged=sum(1 for item in results if item.status == "unchanged"),
        documents_conflict=sum(1 for item in results if item.status == "conflict"),
        documents_failed=sum(1 for item in results if item.status == "failed"),
        chunks_inserted=sum(item.chunks_inserted for item in results),
        chunks_existing=sum(item.chunks_existing for item in results),
    )


def import_knowledge(source_dir: Path, database: Database) -> ImportSummary:
    catalog_path = source_dir / "catalog.json"
    try:
        raw_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise KnowledgeImportError("无法读取知识清单 catalog.json") from error
    except json.JSONDecodeError as error:
        raise KnowledgeImportError("知识清单 catalog.json 不是合法 JSON") from error
    try:
        header = CatalogHeader.model_validate(raw_catalog)
    except ValidationError as error:
        raise KnowledgeImportError(
            f"知识清单格式不合法：{validation_error_message(error)}"
        ) from error
    if header.categories != list(KNOWLEDGE_CATEGORIES):
        raise KnowledgeImportError(
            "知识清单分类必须按固定顺序包含六类：" + "、".join(KNOWLEDGE_CATEGORIES)
        )

    results: list[DocumentImportResult] = []
    for raw_document in header.documents:
        try:
            meta = DocumentMeta.model_validate(raw_document)
        except ValidationError as error:
            results.append(
                DocumentImportResult(
                    catalog_id=_raw_hint(raw_document, "id"),
                    source_url=_raw_hint(raw_document, "source_url"),
                    version=_raw_hint(raw_document, "version"),
                    title=_raw_hint(raw_document, "title"),
                    status="failed",
                    message=f"文档元数据不合法：{validation_error_message(error)}",
                )
            )
            continue

        try:
            chunks = _load_chunks(source_dir, meta)
            prepared = prepare_document(meta, chunks)
        except KnowledgeValidationError as error:
            results.append(
                DocumentImportResult(
                    catalog_id=meta.id,
                    source_url=meta.source_url,
                    version=meta.version,
                    title=meta.title,
                    status="failed",
                    message=str(error),
                )
            )
            continue

        try:
            outcome: DocumentImportResult
            with database.session() as session:
                existing = session.scalars(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.source_url == meta.source_url,
                        KnowledgeDocument.version == meta.version,
                    )
                ).one_or_none()
                if existing is not None:
                    if existing.content_hash != prepared.content_hash:
                        outcome = DocumentImportResult(
                            catalog_id=meta.id,
                            source_url=meta.source_url,
                            version=meta.version,
                            title=meta.title,
                            status="conflict",
                            message="同一来源与版本已存在且内容不一致，已保留原版本",
                        )
                    else:
                        existing_count = session.scalar(
                            select(func.count())
                            .select_from(KnowledgeChunk)
                            .where(KnowledgeChunk.document_id == existing.id)
                        )
                        outcome = DocumentImportResult(
                            catalog_id=meta.id,
                            source_url=meta.source_url,
                            version=meta.version,
                            title=meta.title,
                            status="unchanged",
                            chunks_existing=int(existing_count or 0),
                        )
                else:
                    _insert_document(session, prepared)
                    outcome = DocumentImportResult(
                        catalog_id=meta.id,
                        source_url=meta.source_url,
                        version=meta.version,
                        title=meta.title,
                        status="inserted",
                        chunks_inserted=len(prepared.chunks),
                    )
            results.append(outcome)
        except SQLAlchemyError:
            results.append(
                DocumentImportResult(
                    catalog_id=meta.id,
                    source_url=meta.source_url,
                    version=meta.version,
                    title=meta.title,
                    status="failed",
                    message="写入数据库失败，已回滚该文档并保留原版本",
                )
            )

    return _summary(results)
