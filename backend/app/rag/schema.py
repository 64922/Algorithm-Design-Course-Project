"""知识清单与片段的资料模型、确定性标识、哈希与切分校验。"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.config import PROJECT_ROOT
from app.rag.errors import KnowledgeValidationError

KNOWLEDGE_CATEGORIES: tuple[str, ...] = (
    "购票服务",
    "退票与改签",
    "优惠与特殊票种",
    "行李与物品",
    "进站与乘车",
    "特殊运输情况",
)
DEFAULT_SOURCE_DIR = PROJECT_ROOT / "data" / "knowledge"
KNOWLEDGE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "railmind:knowledge:v1")

ImportStatus = Literal["inserted", "unchanged", "conflict", "failed"]


def _non_blank(value: str, label: str = "字段") -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label}不能为空")
    return normalized


class TableSpec(BaseModel):
    """可选表格结构：表头、单位与行数据，导入时拼接进片段正文。"""

    model_config = ConfigDict(extra="forbid")

    caption: str | None = None
    headers: list[str] = Field(min_length=1)
    units: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(min_length=1)

    @field_validator("caption")
    @classmethod
    def _validate_caption(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _non_blank(value, "表格标题")

    @field_validator("headers")
    @classmethod
    def _validate_headers(cls, value: list[str]) -> list[str]:
        return [_non_blank(item, "表头") for item in value]

    @field_validator("units")
    @classmethod
    def _validate_units(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value]

    @field_validator("rows")
    @classmethod
    def _validate_rows(cls, value: list[list[str]]) -> list[list[str]]:
        return [[cell.strip() for cell in row] for row in value]

    @model_validator(mode="after")
    def _validate_shape(self) -> TableSpec:
        if self.units and len(self.units) != len(self.headers):
            raise ValueError("表格单位数量必须与表头一致")
        for row in self.rows:
            if len(row) != len(self.headers):
                raise ValueError("表格每行列数必须与表头一致")
        return self


class ChunkInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=128)
    position: int = Field(ge=1)
    parent_key: str | None = Field(default=None, max_length=128)
    section: str = Field(min_length=1, max_length=512)
    location: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1)
    related_keys: list[str] = Field(default_factory=list)
    table: TableSpec | None = None

    @field_validator("key", "section", "location")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        return _non_blank(value)

    @field_validator("parent_key")
    @classmethod
    def _validate_parent_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _non_blank(value, "父片段 key")

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("正文 content 不能为空")
        return value.strip()

    @field_validator("related_keys")
    @classmethod
    def _validate_related_keys(cls, value: list[str]) -> list[str]:
        return [_non_blank(item, "交叉引用 key") for item in value]


class ChunkFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunks: list[ChunkInput]


class DocumentMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=32)
    source_url: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=256)
    publisher: str = Field(min_length=1, max_length=128)
    scope: str = Field(min_length=1, max_length=512)
    version: str = Field(min_length=1, max_length=128)
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: list[str] = Field(min_length=1)
    enabled: bool
    unavailable_reason: str | None = None
    file: str | None = None

    @field_validator("id", "category", "source_url", "title", "publisher", "scope", "version")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        return _non_blank(value)

    @field_validator("category")
    @classmethod
    def _validate_category(cls, value: str) -> str:
        if value not in KNOWLEDGE_CATEGORIES:
            raise ValueError(f"分类必须是六类之一：{'、'.join(KNOWLEDGE_CATEGORIES)}")
        return value

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("source_url 必须是 http/https 链接")
        return value

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: list[str]) -> list[str]:
        normalized = [_non_blank(item, "关键词") for item in value]
        if len(set(normalized)) != len(normalized):
            raise ValueError("关键词不能重复")
        return normalized

    @field_validator("unavailable_reason")
    @classmethod
    def _validate_unavailable_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _non_blank(value, "不可用说明")

    @field_validator("file")
    @classmethod
    def _validate_file(cls, value: str | None) -> str | None:
        if value is None:
            return None
        relative = Path(_non_blank(value, "文档文件"))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("文档文件必须是资料目录内的相对路径")
        return relative.as_posix()

    @model_validator(mode="after")
    def _validate_status(self) -> DocumentMeta:
        if self.effective_at is not None and self.expires_at is not None:
            if self.effective_at > self.expires_at:
                raise ValueError("effective_at 不能晚于 expires_at")
        if self.enabled:
            if self.verified_at is None:
                raise ValueError("启用的文档必须填写 verified_at")
            if self.unavailable_reason is not None:
                raise ValueError("启用的文档不能填写 unavailable_reason")
            if self.file is None:
                raise ValueError("启用的文档必须提供片段文件")
        else:
            if not self.unavailable_reason:
                raise ValueError("未启用文档必须填写 unavailable_reason")
        return self


class CatalogHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    categories: list[str]
    documents: list[object] = Field(default_factory=list)


@dataclass(frozen=True)
class PreparedDocument:
    meta: DocumentMeta
    chunks: tuple[ChunkInput, ...]
    document_id: uuid.UUID
    content_hash: str


@dataclass(frozen=True)
class DocumentImportResult:
    catalog_id: str | None
    source_url: str | None
    version: str | None
    title: str | None
    status: ImportStatus
    chunks_inserted: int = 0
    chunks_existing: int = 0
    message: str | None = None


@dataclass(frozen=True)
class ImportSummary:
    results: tuple[DocumentImportResult, ...]
    documents_inserted: int
    documents_unchanged: int
    documents_conflict: int
    documents_failed: int
    chunks_inserted: int
    chunks_existing: int

    @property
    def ok(self) -> bool:
        return self.documents_conflict == 0 and self.documents_failed == 0


def document_id_for(source_url: str, version: str) -> uuid.UUID:
    return uuid.uuid5(KNOWLEDGE_NAMESPACE, f"document:{source_url}:{version}")


def chunk_id_for(document_id: uuid.UUID, position: int) -> uuid.UUID:
    return uuid.uuid5(KNOWLEDGE_NAMESPACE, f"chunk:{document_id}:{position}")


def render_table(table: TableSpec) -> str:
    headers: list[str] = []
    for index, header in enumerate(table.headers):
        unit = table.units[index] if index < len(table.units) else ""
        headers.append(f"{header}（{unit}）" if unit else header)

    def cell(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    lines: list[str] = []
    if table.caption:
        lines.append(table.caption)
        lines.append("")
    lines.append("| " + " | ".join(cell(item) for item in headers) + " |")
    lines.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in table.rows:
        lines.append("| " + " | ".join(cell(item) for item in row) + " |")
    return "\n".join(lines)


def render_chunk_content(chunk: ChunkInput) -> str:
    if chunk.table is None:
        return chunk.content
    return f"{chunk.content}\n\n{render_table(chunk.table)}"


def compute_content_hash(meta: DocumentMeta, chunks: Sequence[ChunkInput]) -> str:
    payload: dict[str, object] = {
        "category": meta.category,
        "source_url": meta.source_url,
        "title": meta.title,
        "publisher": meta.publisher,
        "scope": meta.scope,
        "version": meta.version,
        "effective_at": meta.effective_at.isoformat() if meta.effective_at else None,
        "expires_at": meta.expires_at.isoformat() if meta.expires_at else None,
        "verified_at": meta.verified_at.isoformat() if meta.verified_at else None,
        "keywords": sorted(meta.keywords),
        "enabled": meta.enabled,
        "unavailable_reason": meta.unavailable_reason,
        "chunks": [
            {
                "key": chunk.key,
                "position": chunk.position,
                "parent_key": chunk.parent_key,
                "section": chunk.section,
                "location": chunk.location,
                "content": chunk.content,
                "related_keys": sorted(set(chunk.related_keys)),
                "table": (
                    chunk.table.model_dump(mode="json") if chunk.table is not None else None
                ),
            }
            for chunk in sorted(chunks, key=lambda item: item.position)
        ],
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validation_error_message(error: ValidationError) -> str:
    messages: list[str] = []
    for detail in error.errors(include_input=False):
        location = ".".join(str(part) for part in detail.get("loc", ())) or "文档"
        messages.append(f"{location}: {detail.get('msg', '格式不合法')}")
    return "；".join(messages)


def prepare_document(meta: DocumentMeta, chunks: Sequence[ChunkInput]) -> PreparedDocument:
    prepared_chunks = tuple(sorted(chunks, key=lambda item: item.position))
    if not meta.enabled:
        if prepared_chunks:
            raise KnowledgeValidationError("未启用文档不得包含正文片段")
    elif not prepared_chunks:
        raise KnowledgeValidationError("启用文档必须至少包含一条正文片段")

    by_key: dict[str, ChunkInput] = {}
    positions: set[int] = set()
    for chunk in prepared_chunks:
        if chunk.key in by_key:
            raise KnowledgeValidationError(f"文档内片段 key 重复：{chunk.key}")
        if chunk.position in positions:
            raise KnowledgeValidationError(f"文档内片段 position 重复：{chunk.position}")
        by_key[chunk.key] = chunk
        positions.add(chunk.position)

    for chunk in prepared_chunks:
        if chunk.parent_key is not None:
            if chunk.parent_key not in by_key:
                raise KnowledgeValidationError(
                    f"片段 {chunk.key} 引用的父片段不存在：{chunk.parent_key}"
                )
            current = chunk
            seen: set[str] = {chunk.key}
            while current.parent_key is not None:
                if current.parent_key in seen:
                    raise KnowledgeValidationError(f"片段父子引用存在循环：{chunk.key}")
                seen.add(current.parent_key)
                current = by_key[current.parent_key]
        for related_key in chunk.related_keys:
            if related_key not in by_key:
                raise KnowledgeValidationError(
                    f"片段 {chunk.key} 的交叉引用不存在：{related_key}"
                )
            if related_key == chunk.key:
                raise KnowledgeValidationError(f"片段 {chunk.key} 不能引用自身")

    return PreparedDocument(
        meta=meta,
        chunks=prepared_chunks,
        document_id=document_id_for(meta.source_url, meta.version),
        content_hash=compute_content_hash(meta, prepared_chunks),
    )
