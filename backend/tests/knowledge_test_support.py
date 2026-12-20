from __future__ import annotations

import json
import uuid
from pathlib import Path

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.rag.importer import KNOWLEDGE_CATEGORIES, import_knowledge


def sample_meta(**overrides: object) -> dict[str, object]:
    meta: dict[str, object] = {
        "id": "doc-a",
        "category": "购票服务",
        "source_url": "https://example.test/rules/doc-a.html",
        "title": "测试文档 A",
        "publisher": "测试发布机构",
        "scope": "测试适用范围",
        "version": "2026-12-20",
        "effective_at": None,
        "expires_at": None,
        "verified_at": "2026-12-20",
        "keywords": ["测试", "退票"],
        "enabled": True,
        "unavailable_reason": None,
        "file": None,
    }
    meta.update(overrides)
    return meta


def sample_chunk(
    key: str,
    position: int,
    content: str,
    *,
    section: str = "测试章节 > 条目",
    location: str = "问答 1（原文段落 1-2）",
    parent_key: str | None = None,
    related_keys: list[str] | None = None,
    table: object = None,
) -> dict[str, object]:
    return {
        "key": key,
        "position": position,
        "parent_key": parent_key,
        "section": section,
        "location": location,
        "content": content,
        "related_keys": related_keys or [],
        "table": table,
    }


def write_corpus(
    source_dir: Path,
    documents: list[tuple[dict[str, object], list[dict[str, object]] | None]],
    *,
    categories: list[str] | None = None,
) -> Path:
    source_dir.mkdir(parents=True, exist_ok=True)
    docs_dir = source_dir / "documents"
    if docs_dir.exists():
        for item in docs_dir.glob("*.json"):
            item.unlink()
    docs_dir.mkdir(parents=True, exist_ok=True)
    catalog_documents: list[dict[str, object]] = []
    for meta, chunks in documents:
        entry = dict(meta)
        if chunks is not None:
            file_name = f"documents/{entry['id']}.json"
            entry["file"] = file_name
            (source_dir / file_name).write_text(
                json.dumps({"chunks": chunks}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            entry.setdefault("file", None)
        catalog_documents.append(entry)
    catalog = {
        "schema_version": 1,
        "categories": categories or list(KNOWLEDGE_CATEGORIES),
        "documents": catalog_documents,
    }
    (source_dir / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return source_dir


def import_sample(
    settings: Settings,
    source_dir: Path,
) -> object:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        return import_knowledge(source_dir, database)
    finally:
        database.dispose()


def seed_fixed_knowledge(database: Database) -> None:
    summary = import_knowledge(Path(__file__).resolve().parents[2] / "data" / "knowledge", database)
    assert summary.ok


def insert_historical_document(
    database: Database,
    *,
    source_url: str,
    version: str,
    title: str,
    effective_at: str | None,
    expires_at: str | None,
    verified_at: str | None,
    enabled: bool = True,
    unavailable_reason: str | None = None,
    content: str = "历史版本原文",
) -> tuple[uuid.UUID, uuid.UUID]:
    from datetime import date

    from app.rag.models import KnowledgeChunk, KnowledgeDocument

    document_id = uuid.uuid4()
    chunk_id = uuid.uuid4()

    def parse(value: str | None) -> date | None:
        return date.fromisoformat(value) if value else None

    with database.session() as session:
        session.add(
            KnowledgeDocument(
                id=document_id,
                source_url=source_url,
                title=title,
                publisher="中国铁路12306网站",
                category="优惠与特殊票种",
                scope="测试历史版本",
                version=version,
                effective_at=parse(effective_at),
                expires_at=parse(expires_at),
                verified_at=parse(verified_at),
                keywords=["学生优惠票", "历史版本"],
                content_hash=f"historical-{version}",
                enabled=enabled,
                unavailable_reason=unavailable_reason,
            )
        )
        session.flush()
        session.add(
            KnowledgeChunk(
                id=chunk_id,
                document_id=document_id,
                parent_id=None,
                section=f"历史章节 > {version}",
                position=1,
                content=content,
                related_ids=[],
                location="问答 1（原文段落 1）",
            )
        )
    return document_id, chunk_id
