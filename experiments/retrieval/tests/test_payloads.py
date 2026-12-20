from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

from app.rag.tool_schemas import Evidence

from experiments.retrieval.payloads import _verify_citation


def _evidence() -> Evidence:
    return Evidence(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        version="2026-12-20",
        title="退票规定",
        publisher="中国国家铁路集团",
        category="退票与改签",
        source_url="https://example.test/refund",
        section="问答 1",
        location="第 1 条",
        content="退票规定正文",
        verified_at=date(2026, 12, 20),
        verification_status="VERIFIED",
        rank=1,
        rank_source="RERANK",
        rrf_rank=1,
        bm25_rank=1,
        vector_rank=1,
        rerank_score=1.0,
        expanded_from=None,
        expansion_reason=None,
        elapsed_ms=1.0,
    )


def _service(item: Evidence, **overrides):
    data = {
        "chunk_id": item.chunk_id,
        "document_id": item.document_id,
        "version": item.version,
        "title": item.title,
        "publisher": item.publisher,
        "verification_status": item.verification_status,
        "content": item.content,
        "section": item.section,
        "location": item.location,
        "source_url": item.source_url,
        "available": True,
        **overrides,
    }
    result = SimpleNamespace(
        status=SimpleNamespace(value="SUCCESS"),
        data=SimpleNamespace(**data),
    )
    return SimpleNamespace(get_knowledge_source=lambda _payload: result)


def test_verify_citation_checks_title_publisher_and_verification_status() -> None:
    item = _evidence()
    assert _verify_citation(_service(item), item)["verified"] is True
    for field_name, bad_value in (
        ("title", "伪造标题"),
        ("publisher", "伪造机构"),
        ("verification_status", "UNVERIFIED"),
    ):
        check = _verify_citation(_service(item, **{field_name: bad_value}), item)
        assert check["verified"] is False
        assert check["reason"] == "source_content_or_version_mismatch"
