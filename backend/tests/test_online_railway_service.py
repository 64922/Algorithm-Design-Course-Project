"""W08 #14：在线余票刷新、候选缓存、详情与规划来源选择/失败待核实。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
from online_railway_support import (
    FIXED_NOW,
    LATER_NOW,
    RecordingTransport,
    g2368_record,
    make_client,
    make_line_payload,
    seeded_database,
    ticket_live_payload,
)
from planning_support import (
    city_location,
    make_passengers,
    make_plan,
    make_segment,
)

from app.planning.enums import GapSeverity, IssueCode, RecommendationStatus
from app.planning.service import PlanningService
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus
from app.railway.online_cache import CandidateCache
from app.railway.schemas import (
    CheckAvailabilityInput,
    GetTrainDetailsInput,
    SearchTrainsInput,
)
from app.railway.service import RailwayQueryService

ONLINE = DataSource.ONLINE_JISU
SEARCH = SearchTrainsInput(
    origin="武汉",
    destination="上海",
    departure_date="2026-12-24",
    passenger_count=2,
)


def _plan():
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 24),
            )
        ],
        passengers=make_passengers(2),
    )


def test_check_availability_refreshes_from_original_ticket_query_and_clock(settings) -> None:
    payload = ticket_live_payload()
    requests: list[httpx.Request] = []

    def responder(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/train/ticket"
        return httpx.Response(200, json=payload)

    database = seeded_database(settings)
    client = make_client(responder)
    clock = [FIXED_NOW]
    service = RailwayQueryService(database, clock=lambda: clock[0], online_client=client)
    try:
        searched = service.search_trains(SEARCH, source=ONLINE)
        assert searched.status is ToolStatus.SUCCESS and searched.data is not None
        candidate_id = searched.data.items[0].candidate_id
        clock[0] = LATER_NOW
        updated = g2368_record()
        updated.update({"numed": "5", "priceed": "380.0", "pricewz": "390.0"})
        payload["result"]["list"] = [updated]
        refreshed = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_id,
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=2,
            ),
            source=ONLINE,
        )
        unknown = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_id,
                seat_type=SeatType.NO_SEAT,
                passenger_count=2,
            ),
            source=ONLINE,
        )
        unsupported = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_id,
                seat_type=SeatType.HARD_SLEEPER,
                passenger_count=2,
            ),
            source=ONLINE,
        )
        cache_miss = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=uuid.uuid4(),
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=2,
            ),
            source=ONLINE,
        )
    finally:
        database.dispose()

    assert refreshed.status is ToolStatus.SUCCESS and refreshed.data is not None
    assert refreshed.data.candidate_id == candidate_id
    assert refreshed.data.train_number == "G2368"
    assert refreshed.data.seat_type is SeatType.SECOND_CLASS
    assert refreshed.data.price_fen == 38000
    assert refreshed.data.remaining == 5
    assert refreshed.data.availability is AvailabilityStatus.AVAILABLE
    assert refreshed.data.source is ONLINE
    assert refreshed.data.queried_at == LATER_NOW
    # 刷新使用原查询参数（城市、日期）重调 ticket，且按车次+站码匹配。
    assert len(requests) == 4
    for request in requests[1:]:
        assert request.url.params["start"] == "武汉"
        assert request.url.params["end"] == "上海"
        assert request.url.params["date"] == "2026-12-24"

    assert unknown.status is ToolStatus.SUCCESS and unknown.data is not None
    assert unknown.data.price_fen == 39000
    # “有”无具体张数：余票未知，不当作可用。
    assert unknown.data.remaining is None
    assert unknown.data.availability is AvailabilityStatus.UNKNOWN
    assert unsupported.status is ToolStatus.NO_RESULT
    assert unsupported.data is None and unsupported.error is None
    assert cache_miss.status is ToolStatus.NO_RESULT
    assert cache_miss.data is None
    assert cache_miss.error is not None
    assert "重新查询" in cache_miss.error.message


def test_availability_refresh_propagates_failure_and_missing_train_is_no_result(
    settings,
) -> None:
    state = {"payload": ticket_live_payload(), "mode": "ok"}

    def responder(request: httpx.Request) -> httpx.Response:
        if state["mode"] == "timeout":
            raise httpx.ReadTimeout("slow")
        if state["mode"] == "empty":
            return httpx.Response(
                200,
                json={"status": 0, "msg": "ok", "result": {"list": []}},
            )
        if state["mode"] == "quota":
            return httpx.Response(
                200,
                json={"status": "104", "msg": "请求超过次数限制", "result": ""},
            )
        return httpx.Response(200, json=state["payload"])

    database = seeded_database(settings)
    client = make_client(responder)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW, online_client=client)
    try:
        searched = service.search_trains(SEARCH, source=ONLINE)
        assert searched.data is not None
        candidate_id = searched.data.items[0].candidate_id
        payload = CheckAvailabilityInput(
            candidate_id=candidate_id,
            seat_type=SeatType.SECOND_CLASS,
            passenger_count=2,
        )
        state["mode"] = "empty"
        empty = service.check_availability(payload, source=ONLINE)
        state["mode"] = "timeout"
        timeout = service.check_availability(payload, source=ONLINE)
        state["mode"] = "quota"
        quota = service.check_availability(payload, source=ONLINE)
    finally:
        database.dispose()

    assert empty.status is ToolStatus.NO_RESULT
    assert empty.data is None
    # 空结果是 NO_RESULT，不报故障也不返回旧价格。
    assert empty.error is None
    assert timeout.status is ToolStatus.UNAVAILABLE
    assert timeout.error is not None and timeout.error.code == "RAILWAY_TIMEOUT"
    assert quota.status is ToolStatus.UNAVAILABLE
    assert quota.error is not None and quota.error.code == "RAILWAY_QUOTA_EXHAUSTED"
    assert quota.error.retryable is False


def test_candidate_cache_is_bounded_lru_and_ttl_injectable() -> None:
    now = [FIXED_NOW]
    cache: CandidateCache[int] = CandidateCache(
        max_entries=2,
        ttl_seconds=1800,
        clock=lambda: now[0],
    )
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1  # 刷新 a 的最近使用顺序
    cache.put("c", 3)
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3
    now[0] = FIXED_NOW + timedelta(seconds=1801)
    assert cache.get("a") is None
    assert cache.get("c") is None


def test_cache_ttl_expiry_forces_requery_message(settings) -> None:
    clock = [FIXED_NOW]

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/train/line":
            return httpx.Response(
                200,
                json=make_line_payload(
                    [
                        {
                            "sequenceno": 1,
                            "station": "汉口",
                            "arrivaltime": "-",
                            "departuretime": "07:38",
                        }
                    ]
                ),
            )
        return httpx.Response(200, json=ticket_live_payload())

    database = seeded_database(settings)
    client = make_client(responder)
    service = RailwayQueryService(database, clock=lambda: clock[0], online_client=client)
    try:
        searched = service.search_trains(SEARCH, source=ONLINE)
        assert searched.data is not None
        candidate_id = searched.data.items[0].candidate_id
        clock[0] = FIXED_NOW + timedelta(minutes=31)
        details = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate_id), source=ONLINE
        )
    finally:
        database.dispose()
    assert details.status is ToolStatus.NO_RESULT
    assert details.data is None
    assert details.error is not None and "重新查询" in details.error.message


def test_planning_online_uses_same_standardized_search_and_marks_online_source(
    settings,
) -> None:
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    database = seeded_database(settings)
    client = make_client(transport)
    railway = RailwayQueryService(database, clock=lambda: FIXED_NOW, online_client=client)
    planning = PlanningService(railway=railway, clock=lambda: FIXED_NOW)
    try:
        result = planning.plan_trip(_plan(), source=ONLINE)
        station_window = railway.find_trains_between(
            origin="HKN",
            destination="AOH",
            departure_from=datetime(2026, 12, 23, 16, 0, tzinfo=UTC),
            departure_to=datetime(2026, 12, 24, 16, 0, tzinfo=UTC),
            passenger_count=1,
            source=ONLINE,
        )
    finally:
        database.dispose()

    assert result.source is ONLINE
    assert result.search_scope.source is ONLINE
    assert "ONLINE_JISU" in result.search_scope.coverage_note
    assert "LOCAL_SIMULATED" not in result.search_scope.coverage_note
    assert "ONLINE_JISU" in result.disclaimer
    assert "LOCAL_SIMULATED" not in result.disclaimer
    assert result.feasible
    leg = result.feasible[0].option.segments[0].legs[0]
    assert leg.service_snapshot.train_number == "G2368"
    assert leg.source is ONLINE
    assert result.recommendation is not None
    assert "ONLINE_JISU" in result.recommendation.disclaimer
    assert all("LOCAL_SIMULATED" not in note for note in result.recommendation.notes)
    assert transport.requests[0].url.params["start"] == "武汉"
    assert transport.requests[0].url.params["end"] == "上海"
    assert transport.requests[0].url.params["date"] == "2026-12-24"
    # 指定车站的规划窗口查询同样走在线来源，并用站名而非本地站码请求。
    assert transport.requests[1].url.params["start"] == "汉口"
    assert transport.requests[1].url.params["end"] == "上海虹桥"
    assert station_window
    assert station_window[0].source is ONLINE
    assert station_window[0].train_number == "G2368"


def test_planning_online_failure_marks_data_unavailable_not_no_tickets(settings) -> None:
    errors = []

    def responder(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow secret detail")

    database = seeded_database(settings)
    client = make_client(responder)
    railway = RailwayQueryService(database, clock=lambda: FIXED_NOW, online_client=client)
    planning = PlanningService(railway=railway, clock=lambda: FIXED_NOW)
    try:
        result = planning.plan_trip(
            _plan(), source=ONLINE, on_online_error=errors.append
        )
    finally:
        database.dispose()

    assert result.source is ONLINE
    assert result.feasible == []
    assert result.conflicts == []
    gap_codes = [gap.code for gap in result.coverage_gaps]
    assert IssueCode.DATA_UNAVAILABLE in gap_codes
    assert IssueCode.NO_MATCHING_SERVICE not in gap_codes
    unavailable = next(
        gap for gap in result.coverage_gaps if gap.code is IssueCode.DATA_UNAVAILABLE
    )
    assert unavailable.severity is GapSeverity.UNVERIFIED
    assert "待核实" in unavailable.message and "不判为无票" in unavailable.message
    assert result.recommendation is not None
    assert result.recommendation.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert errors and errors[0].code == "RAILWAY_TIMEOUT"
    assert "secret detail" not in result.model_dump_json()


def test_plan_trip_tool_handler_uses_context_source_and_records_online_failure(
    settings,
) -> None:
    from online_railway_support import make_online_settings

    from app.agent.tool_registry import AgentContext, create_tool_registry
    from app.agent.tool_schemas import PlanTripInput

    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    database = seeded_database(online_settings)
    registry = create_tool_registry(
        database,
        clock=lambda: FIXED_NOW,
        settings=online_settings,
        online_client=make_client(transport),
    )
    try:
        spec = registry.spec("plan_trip")
        assert spec is not None and spec.handler is not None
        context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            railway_source="ONLINE_JISU",
        )
        result = spec.handler(PlanTripInput(plan=_plan()), context)
        assert result.status is ToolStatus.SUCCESS
        assert result.data is not None
        assert result.data.planning_result.source is ONLINE
        assert result.data.planning_result.feasible
        assert context.railway_failures == []
        paths = [request.url.path for request in transport.requests]
        assert paths.count("/train/ticket") == 1
        assert paths.count("/train/line") == 1
        assert result.data.canvas is not None
        assert result.data.canvas.segments[0].legs[0].stops is not None

        local_context = AgentContext(
            run_id=uuid.uuid4(), conversation_id=uuid.uuid4()
        )
        local_result = spec.handler(PlanTripInput(plan=_plan()), local_context)
        assert local_result.status is ToolStatus.SUCCESS
        assert local_result.data is not None
        assert local_result.data.planning_result.source is DataSource.LOCAL_SIMULATED
        assert len(transport.requests) == 2

        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow")

        failing_registry = create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=make_client(timeout_handler),
        )
        failing_spec = failing_registry.spec("plan_trip")
        assert failing_spec is not None and failing_spec.handler is not None
        failing_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            railway_source="ONLINE_JISU",
        )
        failed = failing_spec.handler(PlanTripInput(plan=_plan()), failing_context)
        assert failed.status is ToolStatus.SUCCESS
        assert failed.data is not None
        planning_result = failed.data.planning_result
        assert planning_result.source is ONLINE
        assert planning_result.feasible == []
        assert any(
            gap.code is IssueCode.DATA_UNAVAILABLE
            for gap in planning_result.coverage_gaps
        )
        assert failing_context.railway_failures
        failure = failing_context.railway_failures[0]
        assert failure["tool"] == "plan_trip"
        assert failure["code"] == "RAILWAY_TIMEOUT"
        assert failure["category"] == "TIMEOUT"
        assert failure["failed_query"] is None
    finally:
        database.dispose()
