from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from planning_service_support import FIXED_NOW, FakeLookup
from planning_support import (
    city_location,
    make_passengers,
    make_plan,
    make_segment,
    make_train,
    offer,
    sh_dt,
)

from app.agent.task_graph import TaskDefinition
from app.agent.tool_outcome import TaskExecutionOutcome
from app.agent.tool_schemas import (
    PlanTripData,
    PlanTripOutput,
    PrepareBookingOutput,
    QuoteData,
    SearchTrainsOutput,
)
from app.agent.tool_stage import evidence_relevance, extract_knowledge_evidence
from app.agent.tool_state_records import (
    apply_tool_records,
    build_tool_state_records,
)
from app.conversation.display_refs import merge_display_collections
from app.conversation.state_models import (
    SessionMemory,
    WorkingMemory,
    parse_session_memory,
    parse_working_memory,
)
from app.conversation.state_updates import SOURCE_PRIORITY
from app.planning.schemas import PlanningResult
from app.planning.service import PlanningService
from app.rag.tool_schemas import (
    Evidence,
    EvidenceSufficiency,
    RetrievalTimings,
    RetrievalTrace,
    SearchRailwayKnowledgeData,
    SearchRailwayKnowledgeOutput,
)
from app.railway.enums import SeatType
from app.railway.schemas import SearchTrainsData
from app.tool_contract import ToolStatus

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _outcome(tool: str, result: object, *, status: str = "COMPLETED", params=None):
    return TaskExecutionOutcome(
        task=TaskDefinition(task_id=tool, tool=tool, params=params or {}),
        status=status,
        result=result,  # type: ignore[arg-type]
    )


def _service_plan() -> PlanningResult:
    routes = {
        ("武汉", "上海"): [
            make_train(
                "G1",
                "HKN",
                "AOH",
                sh_dt(25, 8),
                sh_dt(25, 11),
                seats=[offer(SeatType.SECOND_CLASS, 30000, 10)],
            ),
            make_train(
                "G2",
                "HKN",
                "AOH",
                sh_dt(25, 9),
                sh_dt(25, 10),
                seats=[offer(SeatType.SECOND_CLASS, 20000, 10)],
            ),
        ]
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    return service.plan_trip(plan)


def _plan_output(result: PlanningResult, result_set_id: uuid.UUID) -> PlanTripOutput:
    return PlanTripOutput(
        status=ToolStatus.SUCCESS,
        data=PlanTripData(result_set_id=result_set_id, planning_result=result),
        error=None,
        missing_fields=[],
        degraded=False,
    )


def _train_output() -> SearchTrainsOutput:
    train = make_train(
        "G1003",
        "HKN",
        "AOH",
        sh_dt(21, 9),
        sh_dt(21, 10, 30),
        seats=[offer(SeatType.SECOND_CLASS, 20000, 5)],
    )
    data = SearchTrainsData(
        departure_date="2026-12-21",
        passenger_count=1,
        items=[train],
        location_candidates=[],
        source="LOCAL_SIMULATED",  # type: ignore[arg-type]
        queried_at=NOW,
    )
    return SearchTrainsOutput(
        status=ToolStatus.SUCCESS,
        data=data,
        error=None,
        missing_fields=[],
        degraded=False,
    )


def test_plan_trip_and_search_trains_results_build_stable_display_collections() -> None:
    planning = _service_plan()
    assert planning.recommendation is not None
    result_set_id = uuid.uuid4()
    plan_records = build_tool_state_records(
        [_outcome("plan_trip", _plan_output(planning, result_set_id))]
    )
    assert len(plan_records.display_collections) == 1
    collection = plan_records.display_collections[0]
    assert collection.result_set_id == str(result_set_id)
    expected_ids = [
        str(row.option_id) for row in planning.recommendation.recommended
    ]
    assert [item.stable_id for item in collection.items] == expected_ids
    assert collection.items[0].fields["train_numbers"]
    assert collection.items[0].fields["arrival_at"]
    assert collection.expires_at == planning.queried_at + timedelta(minutes=30)

    train_output = _train_output()
    search_records = build_tool_state_records(
        [_outcome("search_trains", train_output, params={"origin": "武汉"})]
    )
    assert len(search_records.display_collections) == 1
    trains = search_records.display_collections[0]
    assert train_output.data is not None
    train = train_output.data.items[0]
    assert trains.kind == "TRAIN"
    assert trains.items[0].stable_id == str(train.candidate_id)
    assert trains.items[0].fields["train_number"] == "G1003"
    assert trains.items[0].fields["arrival_at"] == train.arrival_at.astimezone(UTC).isoformat()
    assert trains.queried_at == NOW

    # 同一 result_set 新版本递增且保留旧版本；活动集合指向最新展示。
    first_session = SessionMemory(
        display_collections=list(plan_records.display_collections),
        active_collection_id=collection.result_set_id,
    )
    merged, active = merge_display_collections(
        list(first_session.display_collections),
        list(search_records.display_collections),
    )
    assert active == search_records.display_collections[0].result_set_id
    again = build_tool_state_records(
        [_outcome("plan_trip", _plan_output(planning, result_set_id))]
    )
    merged, active = merge_display_collections(merged, list(again.display_collections))
    versions = sorted(
        item.display_version
        for item in merged
        if item.result_set_id == str(result_set_id)
    )
    assert versions == [1, 2]
    assert active == str(result_set_id)


def test_failed_or_empty_tool_results_do_not_create_display_collections() -> None:
    failed = SearchTrainsOutput(
        status=ToolStatus.FAILED,
        data=None,
        error=None,
        missing_fields=[],
        degraded=False,
    )
    records = build_tool_state_records([_outcome("search_trains", failed)])
    assert records.display_collections == ()
    assert records.pending_operations == ()


def test_pending_quote_seam_records_real_quote_without_confirming() -> None:
    operation_id = uuid.uuid4()
    target = uuid.uuid4()
    quote = PrepareBookingOutput(
        status=ToolStatus.SUCCESS,
        data=QuoteData(
            operation_id=operation_id,
            quote_type="BOOKING",
            targets=[target],
            fee_fen=12300,
            difference_fen=None,
            expires_at=NOW + timedelta(minutes=10),
            status="PENDING",
        ),
        error=None,
        missing_fields=[],
        degraded=False,
    )
    records = build_tool_state_records([_outcome("prepare_booking", quote)])
    assert len(records.pending_operations) == 1
    pending = records.pending_operations[0]
    assert pending.operation_id == str(operation_id)
    assert pending.confirmed is False
    assert pending.status == "PENDING"
    assert str(target) in pending.targets
    working, session = apply_tool_records(WorkingMemory(), SessionMemory(), records)
    assert working.pending_operation is not None
    assert working.pending_operation.confirmed is False
    assert session.display_collections == []

    cancelled = PrepareBookingOutput(
        status=ToolStatus.SUCCESS,
        data=QuoteData(
            operation_id=uuid.uuid4(),
            quote_type="BOOKING",
            targets=[target],
            status="CANCELLED",
        ),
        error=None,
        missing_fields=[],
        degraded=False,
    )
    assert build_tool_state_records(
        [_outcome("prepare_booking", cancelled)]
    ).pending_operations == ()


def _knowledge_output(
    *,
    rerank_score: float | None,
    rank_source: str = "RERANK",
    status: ToolStatus = ToolStatus.SUCCESS,
    items: list[Evidence] | None = None,
) -> SearchRailwayKnowledgeOutput:
    evidence = items if items is not None else [
        Evidence(
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            version="2026-12-20",
            title="退票规定",
            publisher="中国国家铁路集团",
            category="退票与改签",
            source_url="https://example.test/refund",
            section="问答 1",
            location="第 1 条",
            content="开车前不足 24 小时退票收取相应费用。",
            verified_at=date(2026, 12, 20),
            verification_status="VERIFIED",
            rank=1,
            rank_source=rank_source,  # type: ignore[arg-type]
            rrf_rank=1,
            bm25_rank=1,
            vector_rank=1,
            rerank_score=rerank_score,
            expanded_from=None,
            expansion_reason=None,
            elapsed_ms=1.0,
        )
    ]
    data = SearchRailwayKnowledgeData(
        original_query="退票费怎么收",
        resolved_query="退票费怎么收",
        category=None,
        conditions={},
        items=evidence,
        sufficiency=EvidenceSufficiency(
            level="SUFFICIENT",
            sufficient=True,
            requires_clarification=False,
            missing_fields=[],
            reasons=[],
            conflicts=[],
            official_lookup_url="https://kyfw.12306.cn",
        ),
        timings_ms=RetrievalTimings(
            lexical_ms=0.0,
            vector_ms=0.0,
            fusion_ms=0.0,
            rerank_ms=0.0,
            expansion_ms=0.0,
            total_ms=0.0,
        ),
        queried_at=NOW,
        degraded_reasons=[],
        index_generation="g1",
        embedding_model="fake",
        trace=RetrievalTrace(
            bm25=[],
            vector=[],
            rrf=[],
            rerank=None,
            reranked=False,
            final_chunk_ids=[],
        ),
    )
    return SearchRailwayKnowledgeOutput(
        status=status,
        data=data,
        error=None,
        missing_fields=[],
        degraded=False,
    )


def test_knowledge_evidence_uses_real_scores_intents_topics_and_ignores_failures() -> None:
    assert evidence_relevance(2.0) == round(1.0 / (1.0 + 2.718281828459045 ** -2), 4)
    assert evidence_relevance(None) == 0.0

    output = _knowledge_output(rerank_score=2.0)
    items = extract_knowledge_evidence(
        [_outcome("search_railway_knowledge", output)],
        intents=["QUERY_POLICY", "SEARCH_TRAIN"],
    )
    assert len(items) == 1
    item = items[0]
    assert item.relevance == round(1.0 / (1.0 + 2.718281828459045 ** -2), 4)
    assert item.related_intents == ["QUERY_POLICY", "SEARCH_TRAIN"]
    assert item.topics
    assert any("退票" in topic for topic in item.topics)
    assert "2026-12-20" == item.version
    assert "退票规定" in item.citation

    no_score = _knowledge_output(rerank_score=None, rank_source="RRF_FALLBACK")
    items2 = extract_knowledge_evidence(
        [_outcome("search_railway_knowledge", no_score)], intents=["QUERY_POLICY"]
    )
    assert items2[0].relevance == 0.0
    assert items2[0].related_intents == ["QUERY_POLICY"]

    failed = _knowledge_output(rerank_score=2.0, status=ToolStatus.FAILED)
    assert extract_knowledge_evidence(
        [_outcome("search_railway_knowledge", failed)], intents=["QUERY_POLICY"]
    ) == ()
    assert extract_knowledge_evidence(
        [_outcome("search_railway_knowledge", _knowledge_output(rerank_score=1.0, items=[]))],
        intents=["QUERY_POLICY"],
    ) == ()


def test_priority_single_source_and_apply_records_to_memory() -> None:
    records = build_tool_state_records(
        [_outcome("search_trains", _train_output(), params={"origin": "武汉"})]
    )
    working, session = apply_tool_records(WorkingMemory(), SessionMemory(), records)
    assert working.pending_operation is None
    assert session.display_collections
    assert session.active_collection_id == records.display_collections[0].result_set_id
    assert SOURCE_PRIORITY["CONTEXT"] < SOURCE_PRIORITY["EXPLICIT_DEFAULT"]
    assert SOURCE_PRIORITY["SESSION_REQUIREMENT"] < SOURCE_PRIORITY["CONFIRMED_PLAN"]
    assert parse_session_memory({"session_memory": session.model_dump(mode="json")})
    assert parse_working_memory({"working_memory": working.model_dump(mode="json")})
