from __future__ import annotations

from datetime import UTC, datetime

import pytest
from knowledge_test_support import (
    insert_historical_document,
)
from rag_retrieval_support import (
    FIXED_REFUND_URL,
    FIXED_REGULATION_URL,
    FIXED_STUDENT_URL,
    HashingEncoder,
    WeightedReranker,
    fixed_chunk_id,
    prepare_fixed_database,
)

from app.core.config import Settings
from app.rag.build_index import build_knowledge_index
from app.rag.tool_schemas import SearchRailwayKnowledgeInput
from app.rag.tools import KnowledgeToolService

NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)


@pytest.fixture
def fixed_database(settings: Settings):
    database = prepare_fixed_database(settings)
    try:
        yield database
    finally:
        database.dispose()


def _service(
    settings: Settings,
    database,
    encoder,
    reranker,
) -> KnowledgeToolService:
    return KnowledgeToolService(
        database,
        index_dir=settings.knowledge_index_dir,
        encoder=encoder,
        reranker=reranker,
        clock=lambda: NOW,
    )


def test_search_returns_evidence_ranks_timings_and_exact_rrf_scores(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker([("退票费怎么收", 10.0)])
    build = build_knowledge_index(
        fixed_database, settings.knowledge_index_dir, encoder
    )
    assert build.status == "built"
    assert build.chunks == 68
    assert build.documents == 7

    service = _service(settings, fixed_database, encoder, reranker)
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )

    assert result.status.value == "SUCCESS"
    assert result.error is None
    assert result.degraded is False
    assert result.missing_fields == []
    data = result.data
    assert data is not None
    assert data.original_query == "退票费怎么收？"
    assert data.resolved_query == "退票费怎么收"
    assert data.queried_at == NOW
    assert data.degraded_reasons == []
    assert data.index_generation == build.generation
    assert data.timings_ms.total_ms >= 0.0
    assert data.timings_ms.lexical_ms >= 0.0
    assert data.timings_ms.vector_ms >= 0.0
    assert data.timings_ms.fusion_ms >= 0.0
    assert data.timings_ms.rerank_ms >= 0.0
    assert data.timings_ms.expansion_ms >= 0.0

    items = data.items
    assert items
    assert [item.rank for item in items[:3]] == [1, 2, 3]
    assert items[0].rank == 1
    assert items[0].rank_source == "RERANK"
    assert "退票费怎么收" in items[0].content
    assert items[0].source_url == FIXED_REFUND_URL
    assert items[0].version == "2026-12-20"
    assert items[0].publisher == "中国铁路12306网站"
    assert items[0].verification_status == "VERIFIED"
    assert items[0].verified_at is not None
    assert items[0].section and items[0].location
    assert items[0].rerank_score == 10.0
    assert items[0].elapsed_ms >= 0.0
    assert items[0].expansion_reason is None
    assert len({item.chunk_id for item in items}) == len(items)

    trace = data.trace
    assert trace.reranked is True
    assert 1 <= len(trace.bm25) <= 10
    assert 1 <= len(trace.vector) <= 10
    assert [hit.rank for hit in trace.bm25] == list(range(1, len(trace.bm25) + 1))
    assert [hit.rank for hit in trace.vector] == list(range(1, len(trace.vector) + 1))
    assert trace.bm25[0].chunk_id == items[0].chunk_id

    # RRF 从第 1 名起按 1/(60+rank) 累加，两路都命中时相加。
    bm25_ranks = {hit.chunk_id: hit.rank for hit in trace.bm25}
    vector_ranks = {hit.chunk_id: hit.rank for hit in trace.vector}
    assert trace.rrf
    for hit in trace.rrf:
        expected = 0.0
        if hit.chunk_id in bm25_ranks:
            assert hit.bm25_rank == bm25_ranks[hit.chunk_id]
            expected += 1.0 / (60 + hit.bm25_rank)
        else:
            assert hit.bm25_rank is None
        if hit.chunk_id in vector_ranks:
            assert hit.vector_rank == vector_ranks[hit.chunk_id]
            expected += 1.0 / (60 + hit.vector_rank)
        else:
            assert hit.vector_rank is None
        assert hit.rrf_score == pytest.approx(expected, abs=1e-12)
    assert trace.rrf[0].chunk_id == items[0].chunk_id
    assert trace.rrf[0].rrf_score <= 2.0 / 61.0 + 1e-12
    assert trace.rerank is not None
    assert len(trace.rerank) >= 2
    assert trace.rerank[0].chunk_id == items[0].chunk_id
    assert trace.rerank[0].score == 10.0

    # 法规条文章节也能被检到并保留条号位置。
    regulation = next(
        (item for item in items if item.source_url == FIXED_REGULATION_URL), None
    )
    if regulation is not None:
        assert regulation.section
        assert regulation.location

    sufficiency = data.sufficiency
    assert sufficiency.level == "SUFFICIENT"
    assert sufficiency.sufficient is True
    assert sufficiency.requires_clarification is False
    assert sufficiency.official_lookup_url.startswith("https://www.12306.cn")


def test_category_validity_and_representative_version_filter_before_ranking(
    settings: Settings, fixed_database
) -> None:
    insert_historical_document(
        fixed_database,
        source_url=FIXED_STUDENT_URL,
        version="2025-06-01",
        title="学生",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
        content="历史版本：学生优惠票每学年可购买四次单程学生优惠票。",
    )
    insert_historical_document(
        fixed_database,
        source_url="https://example.test/expired-only",
        version="2025-01-01",
        title="过期独有文档",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
        content="过期独有词：量子纠缠测试不得作为证据。",
    )
    encoder = HashingEncoder()
    reranker = WeightedReranker([("哪些学生可以购买学生优惠票", 10.0)])
    build = build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    assert build.documents == 9
    assert build.chunks == 70

    service = _service(settings, fixed_database, encoder, reranker)
    student = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="哪些学生可以买学生票？",
            resolved_query="哪些学生可以购买学生优惠票",
            category="优惠与特殊票种",
        )
    )
    assert student.status.value == "SUCCESS"
    assert student.data is not None
    assert student.data.items
    assert student.data.items[0].source_url == FIXED_STUDENT_URL
    assert student.data.items[0].version == "2026-12-20"
    assert student.data.items[0].category == "优惠与特殊票种"
    assert all(item.version == "2026-12-20" for item in student.data.items)
    assert all(item.category == "优惠与特殊票种" for item in student.data.items)
    assert all(
        "历史版本" not in item.content for item in student.data.items
    )
    assert len({item.chunk_id for item in student.data.items}) == len(
        student.data.items
    )

    # 已过期文档不参与候选；合法分类内向量仍按契约取前 10 轨迹，但不作为证据。
    expired = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="过期独有词是什么",
            resolved_query="过期独有词",
            category="优惠与特殊票种",
        )
    )
    assert expired.status.value == "NO_RESULT"
    assert expired.data is not None
    assert expired.data.items == []
    assert expired.data.trace.bm25 == []
    assert 1 <= len(expired.data.trace.vector) <= 10
    assert expired.data.trace.final_chunk_ids == []
    assert expired.data.sufficiency.level == "NONE"
    assert expired.data.original_query == "过期独有词是什么"

    unknown_category = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票",
            resolved_query="退票",
            category="不存在的分类",
        )
    )
    assert unknown_category.status.value == "NO_RESULT"
    assert unknown_category.data is not None
    assert unknown_category.data.items == []
    assert unknown_category.error is None


def test_same_clause_parent_and_children_expansion_is_bounded_without_duplicates(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker(
        [
            (
                "因铁路运输企业责任或自然灾害等其他不能正常运输情形导致旅客退票",
                10.0,
            )
        ]
    )
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="自然灾害导致退票怎么办理？",
            resolved_query="第五十条 自然灾害 退票",
        )
    )
    assert result.status.value == "SUCCESS"
    data = result.data
    assert data is not None
    version = "2026-06-01"
    parent_id = fixed_chunk_id(FIXED_REGULATION_URL, version, 5)
    child_ids = {
        fixed_chunk_id(FIXED_REGULATION_URL, version, position)
        for position in (6, 7, 8, 9)
    }
    items = data.items
    chunk_ids = [item.chunk_id for item in items]
    assert len(chunk_ids) == len(set(chunk_ids))
    assert parent_id in chunk_ids
    assert child_ids <= set(chunk_ids)
    assert [item.rank for item in items] == list(range(1, len(items) + 1))
    expanded = [
        item for item in items if item.rank_source == "RELATED_EXPANSION"
    ]
    assert 1 <= len(expanded) <= 4
    assert all(item.rank > 3 for item in expanded)
    assert all(item.expansion_reason in ("parent", "child", "related") for item in expanded)
    assert all(item.rrf_rank is None and item.rerank_score is None for item in expanded)
    assert all(item.expanded_from is not None for item in expanded)
    assert any(
        item.chunk_id in child_ids
        and item.expanded_from == parent_id
        and item.expansion_reason == "child"
        for item in expanded
    ) or all(child_id in chunk_ids[:3] for child_id in child_ids)


def test_child_seed_adds_parent_and_related_cross_reference_expands_one_hop(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker(
        [
            ("（一）在车票发站，退还全部票款", 10.0),
            (
                "因铁路运输企业责任或自然灾害等其他不能正常运输情形导致旅客退票",
                -10.0,
            ),
            ("退票按照本规程第五十条办理", 8.0),
        ]
    )
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)
    version = "2026-06-01"
    parent_id = fixed_chunk_id(FIXED_REGULATION_URL, version, 5)
    child_id = fixed_chunk_id(FIXED_REGULATION_URL, version, 6)

    child_result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="第五十条第一项在发站退多少？",
            resolved_query="第五十条 第（一）项 在车票发站 退还全部票款",
        )
    )
    assert child_result.status.value == "SUCCESS"
    assert child_result.data is not None
    items = child_result.data.items
    assert items[0].chunk_id == child_id
    parent_item = next(item for item in items if item.chunk_id == parent_id)
    assert parent_item.rank_source == "RELATED_EXPANSION"
    assert parent_item.expansion_reason == "parent"
    assert parent_item.expanded_from == child_id
    assert len({item.chunk_id for item in items}) == len(items)

    related_result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="运行中断退票按什么规定？",
            resolved_query="运行中断退票按什么规定",
        )
    )
    assert related_result.status.value == "SUCCESS"
    assert related_result.data is not None
    related_items = related_result.data.items
    article_92 = fixed_chunk_id(FIXED_REGULATION_URL, version, 14)
    assert related_items[0].chunk_id == article_92
    related_parent = next(
        item for item in related_items if item.chunk_id == parent_id
    )
    assert related_parent.rank_source == "RELATED_EXPANSION"
    assert related_parent.expansion_reason == "related"
    assert related_parent.expanded_from == article_92
    assert "第五十条" in related_parent.content
    assert len({item.chunk_id for item in related_items}) == len(related_items)


def test_negation_and_resolved_query_are_preserved_in_trace_and_evidence(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker(
        [
            ("哪些情况不办理退票", 10.0),
            ("新生（毕业生）如何购买学生优惠票", 10.0),
        ]
    )
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)

    negative = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="哪些情况不办理退票？",
            resolved_query="不办理退票的情形有哪些",
        )
    )
    assert negative.status.value == "SUCCESS"
    assert negative.data is not None
    assert negative.data.original_query == "哪些情况不办理退票？"
    assert negative.data.resolved_query == "不办理退票的情形有哪些"
    assert negative.data.items[0].source_url == FIXED_REFUND_URL
    assert "不办理退票" in negative.data.items[0].content
    assert any(
        "车票发站开车后" in item.content for item in negative.data.items
    )

    resolved = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="那毕业生呢",
            resolved_query="毕业生如何购买学生优惠票",
        )
    )
    assert resolved.status.value == "SUCCESS"
    assert resolved.data is not None
    assert resolved.data.original_query == "那毕业生呢"
    assert resolved.data.resolved_query == "毕业生如何购买学生优惠票"
    assert resolved.data.items[0].source_url == FIXED_STUDENT_URL
    assert resolved.data.items[0].title == "学生"
    assert "毕业生" in resolved.data.items[0].content


def test_no_evidence_query_returns_no_result_without_fabricating_citations(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker()
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="量子纠缠是什么",
            resolved_query="量子纠缠",
        )
    )
    assert result.status.value == "NO_RESULT"
    assert result.error is None
    assert result.degraded is False
    assert result.missing_fields == []
    assert result.data is not None
    assert result.data.items == []
    assert result.data.trace.final_chunk_ids == []
    assert result.data.sufficiency.level == "NONE"
    assert result.data.sufficiency.sufficient is False
    assert result.data.sufficiency.requires_clarification is False
    assert result.data.sufficiency.official_lookup_url.startswith("https://www.12306.cn")
    assert reranker.calls == []


def test_weak_common_token_query_keeps_top10_traces_but_is_insufficient_as_evidence(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker()
    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    service = _service(settings, fixed_database, encoder, reranker)
    result = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="量子纠缠火星旅行是什么？",
            resolved_query="量子纠缠火星旅行是什么",
        )
    )
    assert result.status.value == "NO_RESULT"
    assert result.error is None
    assert result.degraded is False
    assert result.data is not None
    assert result.data.items == []
    # 候选检索仍按契约保留 BM25/向量各前 10 轨迹，无证据判断只影响充分性与最终证据。
    assert 1 <= len(result.data.trace.bm25) <= 10
    assert 1 <= len(result.data.trace.vector) <= 10
    assert result.data.trace.final_chunk_ids == []
    assert result.data.sufficiency.level == "NONE"
    assert reranker.calls == []


