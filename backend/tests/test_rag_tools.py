from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from knowledge_test_support import insert_historical_document
from pydantic import ValidationError
from rag_retrieval_support import (
    FIXED_REGULATION_URL,
    HashingEncoder,
    WeightedReranker,
    fixed_chunk_id,
    prepare_fixed_database,
)

from app.core.config import Settings
from app.database.session import Database
from app.rag.build_index import build_knowledge_index
from app.rag.tool_schemas import (
    GetKnowledgeSourceInput,
    SearchRailwayKnowledgeInput,
)
from app.rag.tools import KnowledgeToolService

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)


@pytest.fixture
def fixed_database(settings: Settings):
    database = prepare_fixed_database(settings)
    try:
        yield database
    finally:
        database.dispose()


def _service(settings: Settings, database, encoder=None, reranker=None) -> KnowledgeToolService:
    return KnowledgeToolService(
        database,
        index_dir=settings.knowledge_index_dir,
        encoder=encoder or HashingEncoder(),
        reranker=reranker or WeightedReranker(),
        clock=lambda: NOW,
    )


def _regulation_chunks() -> dict[int, dict[str, object]]:
    data = json.loads(
        (ROOT / "data" / "knowledge" / "documents" / "sale-ticket-means.json").read_text(
            encoding="utf-8"
        )
    )
    return {int(chunk["position"]): chunk for chunk in data["chunks"]}


def test_tool_inputs_reject_unknown_and_blank_fields_and_outputs_have_contract_shape(
    settings: Settings, fixed_database
) -> None:
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(
            original_query="退票",
            resolved_query="退票",
            unexpected="x",
        )
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(original_query="   ", resolved_query="退票")
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(original_query="退票", resolved_query=" ")
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(
            original_query="退票", resolved_query="退票", category=" "
        )
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(
            original_query="退票", resolved_query="退票", conditions={"": "值"}
        )
    with pytest.raises(ValidationError):
        SearchRailwayKnowledgeInput(
            original_query="退票",
            resolved_query="退票",
            conditions={f"k{index}": "v" for index in range(17)},
        )
    normalized = SearchRailwayKnowledgeInput(
        original_query=" 退票 ",
        resolved_query=" 退票费 ",
        conditions={" refund_reason ": " 列车晚点 "},
    )
    assert normalized.original_query == "退票"
    assert normalized.resolved_query == "退票费"
    assert normalized.conditions == {"refund_reason": "列车晚点"}

    with pytest.raises(ValidationError):
        GetKnowledgeSourceInput(chunk_id=uuid.uuid4(), version="v1", extra="x")
    with pytest.raises(ValidationError):
        GetKnowledgeSourceInput(chunk_id=uuid.uuid4(), version=" ")
    with pytest.raises(ValidationError):
        GetKnowledgeSourceInput(chunk_id="not-a-uuid", version="v1")  # type: ignore[arg-type]

    encoder = HashingEncoder()
    reranker = WeightedReranker([("退票费怎么收", 10.0)])
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )
    assert set(result.model_dump().keys()) == {
        "status",
        "data",
        "error",
        "missing_fields",
        "degraded",
    }
    payload = result.model_dump(mode="json")
    assert payload["status"] == "SUCCESS"
    assert payload["error"] is None
    assert payload["degraded"] is False
    assert payload["missing_fields"] == []
    data = payload["data"]
    assert set(data.keys()) == {
        "original_query",
        "resolved_query",
        "category",
        "conditions",
        "items",
        "sufficiency",
        "timings_ms",
        "queried_at",
        "degraded_reasons",
        "index_generation",
        "embedding_model",
        "trace",
    }
    evidence_keys = {
        "chunk_id",
        "document_id",
        "version",
        "title",
        "publisher",
        "category",
        "source_url",
        "section",
        "location",
        "content",
        "verified_at",
        "verification_status",
        "rank",
        "rank_source",
        "rrf_rank",
        "bm25_rank",
        "vector_rank",
        "rerank_score",
        "expanded_from",
        "expansion_reason",
        "elapsed_ms",
    }
    assert set(data["items"][0].keys()) == evidence_keys
    assert set(data["sufficiency"].keys()) == {
        "level",
        "sufficient",
        "requires_clarification",
        "missing_fields",
        "reasons",
        "conflicts",
        "official_lookup_url",
    }
    assert set(data["timings_ms"].keys()) == {
        "lexical_ms",
        "vector_ms",
        "fusion_ms",
        "rerank_ms",
        "expansion_ms",
        "total_ms",
    }
    assert set(data["trace"].keys()) == {
        "bm25",
        "vector",
        "rrf",
        "rerank",
        "reranked",
        "final_chunk_ids",
    }
    assert data["queried_at"]
    for key in ("lexical_ms", "vector_ms", "fusion_ms", "rerank_ms", "expansion_ms", "total_ms"):
        assert data["timings_ms"][key] >= 0.0


def test_get_knowledge_source_returns_exact_version_text_and_related_clauses(
    settings: Settings, fixed_database
) -> None:
    # 即使索引尚未构建，按证据标识/版本读取原文仍直接来自数据库。
    service = _service(settings, fixed_database)
    version = "2026-06-01"
    chunks = _regulation_chunks()
    article_33 = fixed_chunk_id(FIXED_REGULATION_URL, version, 1)
    article_50 = fixed_chunk_id(FIXED_REGULATION_URL, version, 5)
    article_50_1 = fixed_chunk_id(FIXED_REGULATION_URL, version, 6)

    result = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=article_33, version=version)
    )
    assert result.status.value == "SUCCESS"
    assert result.error is None
    assert result.degraded is False
    data = result.data
    assert data is not None
    assert data.chunk_id == article_33
    assert data.version == version
    assert data.title == "铁路旅客运输规程"
    assert data.publisher == "中国国家铁路集团有限公司"
    assert data.category == "特殊运输情况"
    assert data.source_url == FIXED_REGULATION_URL
    assert data.effective_at is not None and data.effective_at.isoformat() == "2026-06-01"
    assert data.expires_at is None
    assert data.verified_at is not None and data.verified_at.isoformat() == "2026-12-20"
    assert data.available is True
    assert data.unavailable_reason is None
    assert data.verification_status == "VERIFIED"
    assert data.section == chunks[1]["section"]
    assert data.location == chunks[1]["location"]
    assert data.content == chunks[1]["content"]
    assert data.position == 1
    assert data.rank is None
    assert data.elapsed_ms >= 0.0
    assert data.queried_at == NOW
    assert data.degraded_reasons == []
    assert [(item.relation, item.chunk_id) for item in data.related_clauses] == [
        ("RELATED", article_50)
    ]
    assert data.related_clauses[0].content == chunks[5]["content"]
    assert "第五十条" in data.related_clauses[0].content

    parent = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=article_50, version=version)
    )
    assert parent.status.value == "SUCCESS"
    assert parent.data is not None
    children = [
        item for item in parent.data.related_clauses if item.relation == "CHILD"
    ]
    assert [item.chunk_id for item in children] == [
        fixed_chunk_id(FIXED_REGULATION_URL, version, position)
        for position in (6, 7, 8, 9)
    ]
    assert all(item.location.startswith("第五十条（") for item in children)

    child = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=article_50_1, version=version)
    )
    assert child.status.value == "SUCCESS"
    assert child.data is not None
    assert [(item.relation, item.chunk_id) for item in child.data.related_clauses] == [
        ("PARENT", article_50)
    ]
    assert "不收退票费" in child.data.related_clauses[0].content

    wrong_version = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=article_33, version="2026-12-21")
    )
    assert wrong_version.status.value == "NO_RESULT"
    assert wrong_version.data is None
    assert wrong_version.error is None

    unknown = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=uuid.uuid4(), version=version)
    )
    assert unknown.status.value == "NO_RESULT"
    assert unknown.data is None
    assert unknown.error is None


def test_get_knowledge_source_historical_expired_is_readable_but_unverified_never_leaks(
    settings: Settings, fixed_database
) -> None:
    service = _service(settings, fixed_database)
    historical_doc, historical_chunk = insert_historical_document(
        fixed_database,
        source_url="https://example.test/historical-tool",
        version="2025-06-01",
        title="历史版本",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
        content="历史版本原文：学生票每学年四次。",
    )
    historical = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=historical_chunk, version="2025-06-01")
    )
    assert historical.status.value == "SUCCESS"
    assert historical.data is not None
    assert historical.data.document_id == historical_doc
    assert historical.data.available is False
    assert historical.data.unavailable_reason is not None
    assert "已失效" in historical.data.unavailable_reason
    assert historical.data.verification_status == "VERIFIED"
    assert historical.data.content == "历史版本原文：学生票每学年四次。"

    unverified_doc, unverified_chunk = insert_historical_document(
        fixed_database,
        source_url="https://example.test/unverified-tool",
        version="2026-12-20",
        title="未核验文档",
        effective_at=None,
        expires_at=None,
        verified_at=None,
        content="未核验正文绝不返回",
    )
    assert unverified_doc
    unverified = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=unverified_chunk, version="2026-12-20")
    )
    assert unverified.status.value == "UNAVAILABLE"
    assert unverified.data is None
    assert unverified.error is not None
    assert unverified.error.code == "KNOWLEDGE_SOURCE_UNAVAILABLE"
    assert unverified.error.retryable is False
    assert "未核验正文绝不返回" not in str(unverified.model_dump())


def test_get_knowledge_source_unavailable_database_returns_retryable_error(
    settings: Settings,
) -> None:
    database = Database(settings)
    try:
        service = KnowledgeToolService(
            database,
            index_dir=settings.knowledge_index_dir,
            encoder=HashingEncoder(),
            reranker=WeightedReranker(),
            clock=lambda: NOW,
        )
        result = service.get_knowledge_source(
            GetKnowledgeSourceInput(chunk_id=uuid.uuid4(), version="2026-12-20")
        )
    finally:
        database.dispose()
    assert result.status.value == "UNAVAILABLE"
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "KNOWLEDGE_SOURCE_UNAVAILABLE"
    assert result.error.retryable is True
    assert str(settings.database_url) not in result.error.message


def test_from_settings_degrades_controllably_when_bge_models_are_missing(
    settings: Settings, fixed_database, tmp_path: Path
) -> None:
    encoder = HashingEncoder()
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    missing_models = settings.model_copy(
        update={
            "knowledge_embedding_model_dir": tmp_path / "missing-embedding",
            "knowledge_reranker_model_dir": tmp_path / "missing-reranker",
        }
    )
    service = KnowledgeToolService.from_settings(
        fixed_database,
        missing_models,
        clock=lambda: NOW,
    )
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )
    assert result.status.value == "SUCCESS"
    assert result.degraded is True
    assert result.data is not None
    reasons = " ".join(result.data.degraded_reasons)
    assert "向量检索模型缺失" in reasons
    assert "重排模型缺失" in reasons
    assert str(tmp_path) not in reasons
    assert result.data.trace.vector == []
    assert result.data.trace.reranked is False
    assert all(
        item.rank_source == "RRF_FALLBACK"
        for item in result.data.items
        if item.rank <= 3
    )
