"""W08 #14：在线客户端错误分类、调用界限、取消与凭据脱敏。"""

from __future__ import annotations

import logging

import httpx
import pytest
from online_railway_support import (
    FAKE_APPKEY,
    FIXED_NOW,
    RecordingTransport,
    error_payload,
    g2368_record,
    load_fixture,
    make_client,
    make_ticket_payload,
    seeded_database,
    ticket_live_payload,
)

from app.railway.enums import DataSource, ToolStatus
from app.railway.online_client import JisuOnlineClient
from app.railway.online_errors import OnlineRailwayError
from app.railway.schemas import SearchTrainsInput
from app.railway.service import RailwayQueryService

ONLINE = DataSource.ONLINE_JISU
SEARCH = SearchTrainsInput(
    origin="武汉",
    destination="上海",
    departure_date="2026-12-25",
    passenger_count=2,
)


def _service(settings, handler, *, max_response_bytes: int | None = None):
    database = seeded_database(settings)
    client = make_client(handler, max_response_bytes=max_response_bytes)
    return database, RailwayQueryService(database, clock=lambda: FIXED_NOW, online_client=client)


@pytest.mark.parametrize(
    ("case", "code", "category", "retryable"),
    [
        ("auth_missing", "RAILWAY_AUTH_ERROR", "AUTH_MISSING", False),
        ("auth_expired", "RAILWAY_AUTH_ERROR", "AUTH_EXPIRED", False),
        ("permission_denied", "RAILWAY_AUTH_ERROR", "PERMISSION_DENIED", False),
        ("quota_exhausted", "RAILWAY_QUOTA_EXHAUSTED", "QUOTA_EXHAUSTED", False),
        ("ip_blocked", "RAILWAY_AUTH_ERROR", "IP_BLOCKED", False),
        ("rate_limited", "RAILWAY_RATE_LIMITED", "RATE_LIMITED", True),
        ("maintenance", "RAILWAY_MAINTENANCE", "MAINTENANCE", False),
        ("disabled", "RAILWAY_SERVICE_UNAVAILABLE", "DISABLED", False),
        ("invalid_train", "RAILWAY_INVALID_REQUEST", "INVALID_PARAMS", False),
        ("invalid_station", "RAILWAY_INVALID_REQUEST", "INVALID_PARAMS", False),
    ],
)
def test_jisu_business_errors_are_classified_without_leaking_secret(
    settings,
    caplog: pytest.LogCaptureFixture,
    case: str,
    code: str,
    category: str,
    retryable: bool,
) -> None:
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=error_payload(case))
    )
    client = make_client(transport)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OnlineRailwayError) as caught:
            client.fetch_ticket("武汉", "上海", "2026-12-25")
    error = caught.value
    assert (error.code, error.category, error.retryable) == (code, category, retryable)
    assert any("\u4e00" <= char <= "\u9fff" for char in error.message)
    assert FAKE_APPKEY not in str(error) and FAKE_APPKEY not in error.message
    assert FAKE_APPKEY not in repr(error)
    assert FAKE_APPKEY not in caplog.text
    assert "Traceback" not in caplog.text
    assert len(transport.requests) == 1

    database, service = _service(settings, transport)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()
    expected_status = (
        ToolStatus.FAILED if code == "RAILWAY_INVALID_REQUEST" else ToolStatus.UNAVAILABLE
    )
    assert result.status is expected_status
    assert result.data is None
    assert result.error is not None
    assert result.error.code == code
    assert result.error.retryable is retryable
    assert FAKE_APPKEY not in result.model_dump_json()
    assert "jisu.test.local" not in result.model_dump_json()


def test_no_data_and_empty_results_are_no_result_not_fault(settings) -> None:
    for payload in (
        error_payload("no_data"),
        load_fixture("jisu_empty_samples.json")["ticket"]["list_empty"],
        load_fixture("jisu_empty_samples.json")["ticket"]["array_empty"],
    ):
        transport = RecordingTransport(lambda request, body=payload: httpx.Response(200, json=body))
        database, service = _service(settings, transport)
        try:
            result = service.search_trains(SEARCH, source=ONLINE)
        finally:
            database.dispose()
        assert result.status is ToolStatus.NO_RESULT
        assert result.data is not None
        assert result.data.items == []
        assert result.data.source is ONLINE
        assert result.error is None
        assert len(transport.requests) == 1


def test_timeout_and_network_errors_retryable_once_without_retry(settings) -> None:
    for exc_type, expected_code in (
        (httpx.ReadTimeout, "RAILWAY_TIMEOUT"),
        (httpx.ConnectError, "RAILWAY_NETWORK_ERROR"),
    ):
        calls = {"count": 0}

        def make_handler(state: dict[str, int], error_type: type[Exception]):
            def handler(request: httpx.Request) -> httpx.Response:
                state["count"] += 1
                raise error_type(
                    f"secret detail {FAKE_APPKEY} https://x.test?appkey={FAKE_APPKEY}"
                )

            return handler

        database, service = _service(settings, make_handler(calls, exc_type))
        try:
            result = service.search_trains(SEARCH, source=ONLINE)
        finally:
            database.dispose()
        assert result.status is ToolStatus.UNAVAILABLE
        assert result.data is None
        assert result.error is not None
        assert result.error.code == expected_code
        assert result.error.retryable is True
        assert calls["count"] == 1
        dumped = result.model_dump_json()
        assert FAKE_APPKEY not in dumped
        assert "secret detail" not in dumped
        assert "x.test" not in dumped


def test_http_status_and_malformed_json_are_classified(settings) -> None:
    cases = [
        (httpx.Response(429, json={"status": 0, "msg": "x"}), "RAILWAY_RATE_LIMITED", True),
        (httpx.Response(500, text="oops"), "RAILWAY_SERVICE_UNAVAILABLE", True),
        (httpx.Response(401, text="no"), "RAILWAY_AUTH_ERROR", False),
        (httpx.Response(200, text="{not-json"), "RAILWAY_MALFORMED_RESPONSE", False),
        (httpx.Response(200, json=["not", "object"]), "RAILWAY_MALFORMED_RESPONSE", False),
    ]
    for response, expected_code, expected_retryable in cases:
        database, service = _service(settings, lambda request, item=response: item)
        try:
            result = service.search_trains(SEARCH, source=ONLINE)
        finally:
            database.dispose()
        assert result.status in {ToolStatus.UNAVAILABLE, ToolStatus.FAILED}
        assert result.data is None
        assert result.error is not None
        assert result.error.code == expected_code
        assert result.error.retryable is expected_retryable
        assert FAKE_APPKEY not in result.model_dump_json()


def test_response_size_limit_aborts_stream_and_closes(settings) -> None:
    closed = {"value": False}

    class ChunkStream(httpx.SyncByteStream):
        def __iter__(self):
            yield from (b"a" * 64, b"b" * 64, b"c" * 64)

        def close(self) -> None:
            closed["value"] = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=ChunkStream(),
            request=request,
        )

    database, service = _service(settings, handler, max_response_bytes=100)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()

    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "RAILWAY_RESPONSE_TOO_LARGE"
    assert result.error.retryable is False
    assert closed["value"] is True
    assert "Traceback" not in result.model_dump_json()


def test_cancel_before_request_makes_no_call_and_returns_safe_failed(settings) -> None:
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    client = make_client(transport)
    with pytest.raises(OnlineRailwayError) as caught:
        client.fetch_ticket("武汉", "上海", "2026-12-25", cancel_check=lambda: True)
    assert caught.value.code == "RAILWAY_CANCELLED"
    assert caught.value.category == "CANCELLED"
    assert caught.value.retryable is False
    assert transport.requests == []

    database, service = _service(settings, transport)
    try:
        result = service.search_trains(
            SEARCH, source=ONLINE, cancel_check=lambda: True
        )
    finally:
        database.dispose()
    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "RAILWAY_CANCELLED"
    assert result.error.retryable is False
    assert transport.requests == []


def test_cancel_mid_stream_stops_iteration_and_closes_response(settings) -> None:
    state = {"cancel": False, "closed": False, "yielded": 0}

    class ChunkStream(httpx.SyncByteStream):
        def __iter__(self):
            for chunk in (b'{"status":0,', b'"msg":"ok",', b'"result":[]}'):
                state["yielded"] += 1
                state["cancel"] = True
                yield chunk

        def close(self) -> None:
            state["closed"] = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=ChunkStream(),
            request=request,
        )

    database, service = _service(settings, handler)
    try:
        result = service.search_trains(
            SEARCH,
            source=ONLINE,
            cancel_check=lambda: state["cancel"],
        )
    finally:
        database.dispose()

    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "RAILWAY_CANCELLED"
    assert state["closed"] is True
    # 第一块后即检测到取消，不应继续读取后续流数据。
    assert state["yielded"] == 1


def test_online_not_configured_is_explicit_not_configured(settings) -> None:
    database = seeded_database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()
    assert result.status is ToolStatus.UNAVAILABLE
    assert result.error is not None
    assert result.error.code == "RAILWAY_NOT_CONFIGURED"
    assert result.error.retryable is False
    assert any("\u4e00" <= char <= "\u9fff" for char in result.error.message)


def test_online_success_does_not_write_or_call_non_read_methods(settings) -> None:
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    database, service = _service(settings, transport)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()
    assert result.status is ToolStatus.SUCCESS
    assert len(transport.requests) == 1
    request = transport.requests[0]
    assert request.method == "GET"
    assert request.url.path == "/train/ticket"
    assert FAKE_APPKEY not in result.model_dump_json()


def test_search_filters_apply_like_local_contract(settings) -> None:
    record = g2368_record()
    payload = make_ticket_payload([record])
    database, service = _service(
        settings, lambda request: httpx.Response(200, json=payload)
    )
    try:
        filtered = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
                train_types=["D"],
            ),
            source=ONLINE,
        )
        no_seat = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
                seat_types=["HARD_SLEEPER"],
            ),
            source=ONLINE,
        )
        after = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
                departure_after="2026-12-25T08:00:00+08:00",
            ),
            source=ONLINE,
        )
    finally:
        database.dispose()
    assert filtered.status is ToolStatus.NO_RESULT
    assert filtered.data is not None and filtered.data.items == []
    assert no_seat.status is ToolStatus.NO_RESULT
    assert after.status is ToolStatus.NO_RESULT


def test_total_deadline_aborts_slow_trickle_and_closes_response() -> None:
    state = {"closed": False, "yielded": 0}
    now = [0.0]

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            for chunk in (
                b'{"status":0,',
                b'"msg":"ok",',
                b'"result":{"list":[]}}',
            ):
                state["yielded"] += 1
                now[0] += 0.04
                yield chunk

        def close(self) -> None:
            state["closed"] = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=SlowStream(),
            request=request,
        )

    transport = httpx.MockTransport(handler)
    client = JisuOnlineClient(
        appkey=FAKE_APPKEY,
        base_url="https://jisu.test.local",
        timeout_seconds=0.05,
        transport=transport,
        monotonic=lambda: now[0],
    )
    with pytest.raises(OnlineRailwayError) as caught:
        client.fetch_ticket("武汉", "上海", "2026-12-25")
    assert caught.value.code == "RAILWAY_TIMEOUT"
    assert caught.value.category == "TIMEOUT"
    assert state["closed"] is True
    assert state["yielded"] == 2


def test_cancel_mid_stream_closes_response_and_writes_no_cache() -> None:
    from app.railway.online_gateway import OnlineRailwayGateway

    normal = OnlineRailwayGateway(
        make_client(
            lambda request: httpx.Response(200, json=ticket_live_payload())
        ),
        clock=lambda: FIXED_NOW,
    )
    expected = normal.search(
        query_start="武汉",
        query_end="上海",
        date_text="2026-12-24",
        passenger_count=2,
        stations=[],
    )
    assert expected and normal.is_cached(expected[0].candidate_id)

    state = {"cancel": False, "closed": False, "yielded": 0}
    body = ticket_live_payload()
    import json as _json

    encoded = _json.dumps(body, ensure_ascii=False).encode("utf-8")
    cut = len(encoded) // 3
    chunks = (encoded[:cut], encoded[cut : cut * 2], encoded[cut * 2 :])

    class CancelStream(httpx.SyncByteStream):
        def __iter__(self):
            for chunk in chunks:
                state["yielded"] += 1
                if state["yielded"] == 1:
                    state["cancel"] = True
                yield chunk

        def close(self) -> None:
            state["closed"] = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=CancelStream(),
            request=request,
        )

    gateway = OnlineRailwayGateway(
        make_client(handler), clock=lambda: FIXED_NOW
    )
    with pytest.raises(OnlineRailwayError) as caught:
        gateway.search(
            query_start="武汉",
            query_end="上海",
            date_text="2026-12-24",
            passenger_count=2,
            stations=[],
            cancel_check=lambda: state["cancel"],
        )
    assert caught.value.code == "RAILWAY_CANCELLED"
    assert caught.value.category == "CANCELLED"
    assert state["closed"] is True
    assert state["yielded"] == 1
    assert gateway.is_cached(expected[0].candidate_id) is False