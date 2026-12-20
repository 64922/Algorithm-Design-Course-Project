from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class CategorySummary:
    name: str
    document_count: int
    available_count: int


@dataclass(frozen=True)
class KnowledgeListItem:
    id: uuid.UUID
    title: str
    publisher: str
    category: str
    scope: str
    version: str
    source_url: str
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: tuple[str, ...]
    available: bool
    unavailable_reason: str | None


@dataclass(frozen=True)
class KnowledgeChunkRecord:
    id: uuid.UUID
    parent_id: uuid.UUID | None
    section: str
    position: int
    location: str
    content: str
    related_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class KnowledgeVersion:
    id: uuid.UUID
    version: str
    enabled: bool
    available: bool
    verified_at: date | None
    effective_at: date | None
    expires_at: date | None
    unavailable_reason: str | None


@dataclass(frozen=True)
class KnowledgeDetail:
    id: uuid.UUID
    title: str
    publisher: str
    category: str
    scope: str
    version: str
    source_url: str
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: tuple[str, ...]
    available: bool
    unavailable_reason: str | None
    chunks: tuple[KnowledgeChunkRecord, ...]
    versions: tuple[KnowledgeVersion, ...]


@dataclass(frozen=True)
class KnowledgeList:
    categories: tuple[CategorySummary, ...]
    items: tuple[KnowledgeListItem, ...]
    total: int
