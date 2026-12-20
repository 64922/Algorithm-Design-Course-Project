"""知识检索索引的格式、清单模型、规范 JSON、来源指纹与载荷校验。

该模块只处理纯数据格式与校验，不读写文件系统或数据库；
``index_store`` 负责数据库快照、原子加载与适用版本过滤。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from datetime import date
from typing import Literal, cast

import numpy as np
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.rag.bm25 import BM25Index, build_bm25
from app.rag.schema import KNOWLEDGE_CATEGORIES
from app.rag.tokenization import TOKENIZER_VERSION, tokenize

INDEX_FORMAT_VERSION = 1
CURRENT_FILENAME = "current.json"
VERSIONS_DIRNAME = "versions"
CHUNKS_FILENAME = "chunks.json"
BM25_FILENAME = "bm25.json"
VECTORS_FILENAME = "vectors.npy"
MANIFEST_FILENAME = "manifest.json"
_GENERATION_PATTERN = re.compile(r"^[0-9a-f]{16}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_VECTOR_NORM_TOLERANCE = 1e-3


def canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def non_blank_value(value: str, label: str) -> str:
    if not value.strip():
        raise ValueError(f"{label}不能为空")
    return value


class IndexDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    source_url: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=256)
    publisher: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=32)
    scope: str = Field(min_length=1, max_length=512)
    version: str = Field(min_length=1, max_length=128)
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: list[str] = Field(min_length=1)
    content_hash: str = Field(min_length=1, max_length=128)
    enabled: bool
    unavailable_reason: str | None = None

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("知识来源必须是 http/https 链接")
        return value

    @field_validator("category")
    @classmethod
    def _validate_category(cls, value: str) -> str:
        if value not in KNOWLEDGE_CATEGORIES:
            raise ValueError("知识分类必须是六类之一")
        return value

    @field_validator("title", "publisher", "scope", "version", "content_hash")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return non_blank_value(value, "字段")

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("关键词不能为空")
        return value

    @model_validator(mode="after")
    def _validate_searchable(self) -> IndexDocument:
        if not self.enabled:
            raise ValueError("未启用文档不得进入检索索引")
        if self.verified_at is None:
            raise ValueError("未核验文档不得进入检索索引")
        if self.effective_at is not None and self.expires_at is not None:
            if self.effective_at > self.expires_at:
                raise ValueError("生效日期不能晚于失效日期")
        return self


class IndexChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    related_ids: list[uuid.UUID] = Field(default_factory=list)
    section: str = Field(min_length=1, max_length=512)
    position: int = Field(ge=1)
    location: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1)

    @field_validator("section", "location", "content")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return non_blank_value(value, "片段字段")

    @model_validator(mode="after")
    def _validate_refs(self) -> IndexChunk:
        if self.parent_id == self.chunk_id:
            raise ValueError("片段不能以自身为父片段")
        if self.chunk_id in self.related_ids:
            raise ValueError("片段不能引用自身")
        if len(set(self.related_ids)) != len(self.related_ids):
            raise ValueError("交叉引用不能重复")
        return self


class EmbeddingMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    query_instruction_version: str = Field(min_length=1)


class IndexFileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str
    rows: int = Field(ge=0)
    dimension: int | None = Field(default=None, ge=1)

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_PATTERN.match(value):
            raise ValueError("文件摘要格式不合法")
        return value


class IndexFiles(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    chunks: IndexFileEntry = Field(alias=CHUNKS_FILENAME)
    bm25: IndexFileEntry = Field(alias=BM25_FILENAME)
    vectors: IndexFileEntry = Field(alias=VECTORS_FILENAME)


class IndexCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    documents: int = Field(ge=0)
    chunks: int = Field(ge=0)


class IndexManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index_format_version: Literal[1]
    tokenizer_version: str = Field(min_length=1)
    embedding: EmbeddingMeta
    counts: IndexCounts
    dimension: int = Field(ge=1)
    corpus_fingerprint: str
    files: IndexFiles

    @field_validator("corpus_fingerprint")
    @classmethod
    def _validate_fingerprint(cls, value: str) -> str:
        if not _SHA256_PATTERN.match(value):
            raise ValueError("来源指纹格式不合法")
        return value


class CurrentPointer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index_format_version: Literal[1]
    generation: str
    manifest_sha256: str

    @field_validator("generation")
    @classmethod
    def _validate_generation(cls, value: str) -> str:
        if not _GENERATION_PATTERN.match(value):
            raise ValueError("索引代号格式不合法")
        return value

    @field_validator("manifest_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_PATTERN.match(value):
            raise ValueError("清单摘要格式不合法")
        return value

    @model_validator(mode="after")
    def _validate_pointer(self) -> CurrentPointer:
        if self.generation != self.manifest_sha256[:16]:
            raise ValueError("索引代号与清单摘要不一致")
        return self


def document_sort_key(document: IndexDocument) -> tuple[str, str, str]:
    return (document.source_url, document.version, document.document_id.hex)


def chunk_sort_key(
    document_order: dict[uuid.UUID, int], chunk: IndexChunk
) -> tuple[int, int, str]:
    return (
        document_order.get(chunk.document_id, len(document_order)),
        chunk.position,
        chunk.chunk_id.hex,
    )


def validate_corpus(
    documents: Sequence[IndexDocument], chunks: Sequence[IndexChunk]
) -> None:
    if len({document.document_id for document in documents}) != len(documents):
        raise ValueError("索引文档 ID 重复")
    documents_by_id = {document.document_id: document for document in documents}
    if len({chunk.chunk_id for chunk in chunks}) != len(chunks):
        raise ValueError("索引片段 ID 重复")
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    positions: set[tuple[uuid.UUID, int]] = set()
    for chunk in chunks:
        if chunk.document_id not in documents_by_id:
            raise ValueError("索引片段引用了不存在的文档")
        position_key = (chunk.document_id, chunk.position)
        if position_key in positions:
            raise ValueError("同一文档内片段位置重复")
        positions.add(position_key)
        if chunk.parent_id is not None:
            parent = chunks_by_id.get(chunk.parent_id)
            if parent is None or parent.document_id != chunk.document_id:
                raise ValueError("索引片段父引用缺失或跨版本")
            seen = {chunk.chunk_id}
            current = chunk
            while current.parent_id is not None:
                if current.parent_id in seen:
                    raise ValueError("索引片段父子引用存在循环")
                seen.add(current.parent_id)
                parent_chunk = chunks_by_id.get(current.parent_id)
                if parent_chunk is None:
                    raise ValueError("索引片段父引用缺失")
                current = parent_chunk
        for related_id in chunk.related_ids:
            target = chunks_by_id.get(related_id)
            if target is None or target.document_id != chunk.document_id:
                raise ValueError("索引片段交叉引用缺失或跨版本")


def corpus_fingerprint(
    documents: Sequence[IndexDocument], chunks: Sequence[IndexChunk]
) -> str:
    ordered_documents = sorted(documents, key=document_sort_key)
    document_order = {
        document.document_id: index for index, document in enumerate(ordered_documents)
    }
    ordered_chunks = sorted(
        chunks, key=lambda chunk: chunk_sort_key(document_order, chunk)
    )
    payload = {
        "documents": [document.model_dump(mode="json") for document in ordered_documents],
        "chunks": [chunk.model_dump(mode="json") for chunk in ordered_chunks],
    }
    return sha256_hex(canonical_json(payload).encode("utf-8"))


def chunk_search_text(document: IndexDocument, chunk: IndexChunk) -> str:
    return "\n".join(
        [document.title, chunk.section, " ".join(document.keywords), chunk.content]
    )


def chunks_payload(
    documents: Sequence[IndexDocument], chunks: Sequence[IndexChunk]
) -> dict[str, object]:
    return {
        "schema_version": INDEX_FORMAT_VERSION,
        "documents": [document.model_dump(mode="json") for document in documents],
        "chunks": [chunk.model_dump(mode="json") for chunk in chunks],
    }


def _parse_chunks_payload(
    raw: object,
) -> tuple[tuple[IndexDocument, ...], tuple[IndexChunk, ...]]:
    if not isinstance(raw, dict):
        raise ValueError("索引正文文件格式不合法")
    payload = cast(dict[str, object], raw)
    if payload.get("schema_version") != INDEX_FORMAT_VERSION:
        raise ValueError("索引正文文件版本不匹配")
    documents_raw = payload.get("documents")
    chunks_raw = payload.get("chunks")
    if not isinstance(documents_raw, list) or not isinstance(chunks_raw, list):
        raise ValueError("索引正文文件缺少文档或片段列表")
    try:
        documents = tuple(IndexDocument.model_validate(item) for item in documents_raw)
        chunks = tuple(IndexChunk.model_validate(item) for item in chunks_raw)
    except ValidationError as error:
        raise ValueError("索引正文或片段映射字段不合法") from error
    validate_corpus(documents, chunks)
    return documents, chunks


def validate_index_payloads(
    raw_chunks: object,
    raw_bm25: object,
    vectors: np.ndarray,
    manifest: IndexManifest,
) -> tuple[
    tuple[IndexDocument, ...],
    tuple[IndexChunk, ...],
    BM25Index,
]:
    documents, chunks = _parse_chunks_payload(raw_chunks)
    if manifest.counts.documents != len(documents) or manifest.counts.chunks != len(chunks):
        raise ValueError("索引行数与清单不一致")
    if manifest.tokenizer_version != TOKENIZER_VERSION:
        raise ValueError("索引分词版本不匹配")
    if manifest.files.chunks.rows != len(documents) or manifest.files.bm25.rows != len(
        chunks
    ) or manifest.files.vectors.rows != len(chunks):
        raise ValueError("索引文件行数与清单不一致")
    if manifest.files.chunks.dimension is not None or manifest.files.bm25.dimension is not None:
        raise ValueError("正文或关键词索引维度声明不合法")
    if manifest.files.vectors.dimension != manifest.dimension:
        raise ValueError("向量矩阵维度与清单不一致")
    if corpus_fingerprint(documents, chunks) != manifest.corpus_fingerprint:
        raise ValueError("索引来源指纹与正文不一致")

    stored_bm25 = BM25Index.from_payload(raw_bm25)
    documents_by_id = {document.document_id: document for document in documents}
    tokenized_documents = [
        tokenize(chunk_search_text(documents_by_id[chunk.document_id], chunk))
        for chunk in chunks
    ]
    rebuilt_bm25 = build_bm25(tokenized_documents)
    if stored_bm25.to_payload() != rebuilt_bm25.to_payload():
        raise ValueError("关键词索引与正文不一致")

    if not isinstance(vectors, np.ndarray) or vectors.dtype != np.float32:
        raise ValueError("向量矩阵类型不合法")
    if (
        vectors.ndim != 2
        or vectors.shape[0] != len(chunks)
        or vectors.shape[1] != manifest.dimension
    ):
        raise ValueError("向量矩阵形状与片段数量或维度不一致")
    if not bool(np.all(np.isfinite(vectors))):
        raise ValueError("向量矩阵包含非有限值")
    if len(chunks) > 0:
        norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
        if bool(np.any(np.abs(norms - 1.0) > _VECTOR_NORM_TOLERANCE)):
            raise ValueError("向量矩阵未归一化")
    return documents, chunks, stored_bm25
