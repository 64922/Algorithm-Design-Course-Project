"""知识检索索引的数据库快照、加载校验与适用版本过滤。

索引目录布局::

    <knowledge_index_dir>/
      current.json                      # 原子替换的指针，指向唯一当前版本
      versions/<generation>/
        manifest.json                   # 版本、计数、摘要与来源指纹
        chunks.json                     # 正文、文档元数据与片段映射
        bm25.json                       # 关键词倒排索引
        vectors.npy                     # 归一化向量矩阵（float32）

``current.json`` 指向的四个文件必须同一 generation 且通过全部校验；
任一校验失败都拒绝加载，不混用旧正文/新矩阵或伪造结果。
"""

from __future__ import annotations

import io
import json
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.rag.availability import availability
from app.rag.bm25 import BM25Index
from app.rag.errors import (
    KnowledgeIndexInvalid,
    KnowledgeIndexUnavailable,
    KnowledgeValidationError,
)
from app.rag.index_format import (
    BM25_FILENAME,
    CHUNKS_FILENAME,
    CURRENT_FILENAME,
    MANIFEST_FILENAME,
    VECTORS_FILENAME,
    VERSIONS_DIRNAME,
    CurrentPointer,
    IndexChunk,
    IndexDocument,
    IndexFileEntry,
    IndexManifest,
    chunk_sort_key,
    corpus_fingerprint,
    document_sort_key,
    sha256_hex,
    validate_corpus,
    validate_index_payloads,
)
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.rag.schema import KNOWLEDGE_CATEGORIES


@dataclass(frozen=True)
class CorpusSnapshot:
    documents: tuple[IndexDocument, ...]
    chunks: tuple[IndexChunk, ...]
    fingerprint: str


@dataclass(frozen=True)
class LoadedIndex:
    generation: str
    manifest: IndexManifest
    documents: tuple[IndexDocument, ...]
    chunks: tuple[IndexChunk, ...]
    bm25: BM25Index
    vectors: np.ndarray
    documents_by_id: dict[uuid.UUID, IndexDocument]
    chunks_by_id: dict[uuid.UUID, IndexChunk]
    chunk_indices_by_id: dict[uuid.UUID, int]
    children_by_parent: dict[uuid.UUID, tuple[uuid.UUID, ...]]


def load_corpus_snapshot(session: Session) -> CorpusSnapshot:
    """从数据库读取已启用且已核验的版本作为检索语料，并校验来源与片段对应关系。"""

    document_rows = list(
        session.scalars(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.enabled.is_(True),
                KnowledgeDocument.verified_at.is_not(None),
            )
            .order_by(
                KnowledgeDocument.source_url,
                KnowledgeDocument.version,
                KnowledgeDocument.id,
            )
        )
    )
    documents: list[IndexDocument] = []
    try:
        for row in document_rows:
            documents.append(
                IndexDocument(
                    document_id=row.id,
                    source_url=row.source_url,
                    title=row.title,
                    publisher=row.publisher,
                    category=row.category,
                    scope=row.scope,
                    version=row.version,
                    effective_at=row.effective_at,
                    expires_at=row.expires_at,
                    verified_at=row.verified_at,
                    keywords=list(row.keywords),
                    content_hash=row.content_hash,
                    enabled=row.enabled,
                    unavailable_reason=row.unavailable_reason,
                )
            )
    except (ValidationError, TypeError) as error:
        raise KnowledgeValidationError("当前知识库文档元数据不合法，无法核对索引") from error

    document_ids = [document.document_id for document in documents]
    chunk_rows: list[KnowledgeChunk] = []
    if document_ids:
        chunk_rows = list(
            session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(document_ids))
            )
        )
    chunks: list[IndexChunk] = []
    try:
        for chunk_row in chunk_rows:
            related_ids: list[uuid.UUID] = []
            for raw_id in chunk_row.related_ids:
                related_ids.append(uuid.UUID(str(raw_id)))
            chunks.append(
                IndexChunk(
                    chunk_id=chunk_row.id,
                    document_id=chunk_row.document_id,
                    parent_id=chunk_row.parent_id,
                    related_ids=related_ids,
                    section=chunk_row.section,
                    position=chunk_row.position,
                    location=chunk_row.location,
                    content=chunk_row.content,
                )
            )
    except (ValidationError, TypeError, ValueError) as error:
        raise KnowledgeValidationError("当前知识库片段对应关系不合法，无法核对索引") from error

    ordered_documents = tuple(sorted(documents, key=document_sort_key))
    document_order = {
        document.document_id: index for index, document in enumerate(ordered_documents)
    }
    ordered_chunks = tuple(
        sorted(chunks, key=lambda chunk: chunk_sort_key(document_order, chunk))
    )
    try:
        validate_corpus(ordered_documents, ordered_chunks)
    except ValueError as error:
        raise KnowledgeValidationError("当前知识库片段对应关系或来源校验失败") from error
    return CorpusSnapshot(
        documents=ordered_documents,
        chunks=ordered_chunks,
        fingerprint=corpus_fingerprint(ordered_documents, ordered_chunks),
    )


def _read_file(directory: Path, name: str, entry: IndexFileEntry) -> bytes:
    path = directory / name
    if not path.is_file() or not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"索引文件缺失：{name}")
    data = path.read_bytes()
    if sha256_hex(data) != entry.sha256:
        raise ValueError(f"索引文件摘要不匹配：{name}")
    return data


def load_version_directory(
    version_dir: Path, *, expected_generation: str | None = None
) -> LoadedIndex:
    """加载并校验单个 generation 目录；任何不一致都抛 KnowledgeIndexInvalid。"""

    try:
        manifest_path = version_dir / MANIFEST_FILENAME
        if not manifest_path.is_file():
            raise KnowledgeIndexInvalid("铁路知识索引清单缺失，请重新构建索引")
        raw_manifest = manifest_path.read_bytes()
        manifest_sha256 = sha256_hex(raw_manifest)
        if expected_generation is not None and manifest_sha256[:16] != expected_generation:
            raise ValueError("索引清单摘要与目录代号不一致")
        manifest = IndexManifest.model_validate(json.loads(raw_manifest.decode("utf-8")))
        chunks_bytes = _read_file(version_dir, CHUNKS_FILENAME, manifest.files.chunks)
        bm25_bytes = _read_file(version_dir, BM25_FILENAME, manifest.files.bm25)
        vectors_bytes = _read_file(version_dir, VECTORS_FILENAME, manifest.files.vectors)
        raw_chunks = json.loads(chunks_bytes.decode("utf-8"))
        raw_bm25 = json.loads(bm25_bytes.decode("utf-8"))
        vectors = np.load(io.BytesIO(vectors_bytes), allow_pickle=False)
        documents, chunks, bm25 = validate_index_payloads(
            raw_chunks, raw_bm25, vectors, manifest
        )
    except KnowledgeIndexInvalid:
        raise
    except (
        OSError,
        ValueError,
        EOFError,
        ValidationError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as error:
        raise KnowledgeIndexInvalid("铁路知识索引校验失败，请重新构建索引") from error

    documents_by_id = {document.document_id: document for document in documents}
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    chunk_indices_by_id = {chunk.chunk_id: index for index, chunk in enumerate(chunks)}
    children: dict[uuid.UUID, list[uuid.UUID]] = {}
    for chunk in chunks:
        if chunk.parent_id is not None:
            children.setdefault(chunk.parent_id, []).append(chunk.chunk_id)
    generation = expected_generation or manifest_sha256[:16]
    return LoadedIndex(
        generation=generation,
        manifest=manifest,
        documents=documents,
        chunks=chunks,
        bm25=bm25,
        vectors=vectors,
        documents_by_id=documents_by_id,
        chunks_by_id=chunks_by_id,
        chunk_indices_by_id=chunk_indices_by_id,
        children_by_parent={key: tuple(value) for key, value in children.items()},
    )


def load_index(index_dir: Path) -> LoadedIndex:
    root = Path(index_dir)
    pointer_path = root / CURRENT_FILENAME
    if not pointer_path.is_file():
        raise KnowledgeIndexUnavailable("铁路知识索引尚未构建")
    try:
        raw_pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        pointer = CurrentPointer.model_validate(raw_pointer)
    except (OSError, ValueError, ValidationError, UnicodeDecodeError) as error:
        raise KnowledgeIndexInvalid("铁路知识索引指针损坏，请重新构建索引") from error
    versions_root = (root / VERSIONS_DIRNAME).resolve()
    version_dir = (versions_root / pointer.generation).resolve()
    if not version_dir.is_relative_to(versions_root) or not version_dir.is_dir():
        raise KnowledgeIndexInvalid("铁路知识索引版本目录缺失，请重新构建索引")
    loaded = load_version_directory(version_dir, expected_generation=pointer.generation)
    manifest_path = version_dir / MANIFEST_FILENAME
    try:
        manifest_sha256 = sha256_hex(manifest_path.read_bytes())
    except OSError as error:
        raise KnowledgeIndexInvalid("铁路知识索引清单不可读，请重新构建索引") from error
    if manifest_sha256 != pointer.manifest_sha256:
        raise KnowledgeIndexInvalid("铁路知识索引清单与指针不一致，请重新构建索引")
    return loaded


def select_eligible_indices(
    index: LoadedIndex, *, today: date, category: str | None
) -> list[int]:
    """按适用分类与 Asia/Shanghai 当日有效版本过滤候选片段下标。"""

    if category is not None and category not in KNOWLEDGE_CATEGORIES:
        return []
    grouped: dict[str, list[IndexDocument]] = {}
    for document in index.documents:
        grouped.setdefault(document.source_url, []).append(document)
    selected_ids: set[uuid.UUID] = set()
    for documents in grouped.values():
        ordered = sorted(
            documents,
            key=lambda item: (item.version, item.document_id.hex),
            reverse=True,
        )
        for document in ordered:
            available, _reason = availability(document, today)
            if available:
                if category is None or document.category == category:
                    selected_ids.add(document.document_id)
                break
    return [
        chunk_index
        for chunk_index, chunk in enumerate(index.chunks)
        if chunk.document_id in selected_ids
    ]
