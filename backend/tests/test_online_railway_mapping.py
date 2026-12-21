"""W08 #14：极速数据脱敏响应回放的标准化映射（站码/时区/席别/余票/金额/经停）。"""

from __future__ import annotations

import socket
import uuid
from datetime import datetime

import httpx
import pytest
from online_railway_support import (
    FIXED_NOW,
    LATER_NOW,
    g2368_record,
    line_live_payload,
    load_fixture,
    make_client,
    make_line_payload,
    make_ticket_payload,
    seeded_database,
    ticket_live_payload,
)

from app.core.time import SHANGHAI_TZ
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus
from app.railway.schemas import (
    GetTrainDetailsInput,
    SearchTrainsInput,
)
from app.railway.service import RailwayQueryService

ONLINE = DataSource.ONLINE_JISU
SEARCH = SearchTrainsInput(
    origin="武汉",
    destination="上海",
    departure_date="2026-12-25",
    passenger_count=2,
)


def _online_service(settings, handler, clock=lambda: FIXED_NOW):
    database = seeded_database(settings)
    client = make_client(handler)
    service = RailwayQueryService(database, clock=clock, online_client=client)
    return database, service


def test_ticket_live_derived_replay_maps_station_codes_time_utc_price_and_seats(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def responder(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/train/ticket"
        return httpx.Response(200, json=ticket_live_payload())

    def forbidden_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("离线回放测试不得创建真实网络连接")

    monkeypatch.setattr(socket.socket, "connect", forbidden_connect)
    monkeypatch.setattr(socket, "create_connection", forbidden_connect)
    database, service = _online_service(settings, responder)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()

    assert result.status is ToolStatus.SUCCESS
    assert result.error is None
    assert result.data is not None
    assert result.data.source is ONLINE
    assert result.data.queried_at == FIXED_NOW
    assert result.data.departure_date == "2026-12-25"
    assert result.data.passenger_count == 2
    assert [train.train_number for train in result.data.items] == ["G2368"]
    train = result.data.items[0]
    assert train.source is ONLINE
    assert train.queried_at == FIXED_NOW
    assert train.train_type.value == "G"
    assert train.train_type_name == "高铁"
    assert train.origin_station.name == "汉口"
    assert train.origin_station.station_code == "HKN"
    assert train.origin_station.city == "武汉"
    assert train.destination_station.name == "上海虹桥"
    assert train.destination_station.station_code == "AOH"
    assert train.destination_station.city == "上海"
    assert train.departure_at == datetime(2026, 12, 25, 7, 38, tzinfo=SHANGHAI_TZ)
    assert train.departure_at.tzinfo is not None
    assert train.arrival_at == datetime(2026, 12, 25, 13, 2, tzinfo=SHANGHAI_TZ)
    assert train.duration_minutes == 324
    assert [seat.seat_type for seat in train.seats] == [
        SeatType.BUSINESS_CLASS,
        SeatType.FIRST_CLASS,
        SeatType.SECOND_CLASS,
        SeatType.NO_SEAT,
    ]
    business, first, second, no_seat = train.seats
    assert (business.price_fen, business.remaining, business.availability) == (
        114500,
        5,
        AvailabilityStatus.AVAILABLE,
    )
    assert (first.price_fen, first.remaining, first.availability) == (
        59300,
        11,
        AvailabilityStatus.AVAILABLE,
    )
    # W01 已确认 “有/充足” 无具体张数：按接口约定剩余未知，不当作多人可用。
    assert (second.price_fen, second.remaining, second.availability) == (
        37100,
        None,
        AvailabilityStatus.UNKNOWN,
    )
    assert (no_seat.price_fen, no_seat.remaining, no_seat.availability) == (
        37100,
        None,
        AvailabilityStatus.UNKNOWN,
    )
    assert all(seat.required_passengers == 2 for seat in train.seats)
    # 稳定候选 ID 由车次、站码、日期与出发时刻确定性派生。
    expected_id = uuid.uuid5(
        uuid.NAMESPACE_URL, "railmind:online:jisu:G2368:HKN:AOH:20261225:07:38"
    )
    assert train.candidate_id == expected_id
    assert len(calls) == 1
    assert calls[0].url.params["appkey"] == "unit-test-secret-appkey-9271"
    assert calls[0].url.params["start"] == "武汉"
    assert calls[0].url.params["end"] == "上海"
    assert calls[0].url.params["date"] == "2026-12-25"
    assert calls[0].method == "GET"


def test_documented_ticket_sample_maps_missing_prices_and_unsold_dash_semantics(
    settings,
) -> None:
    payload = load_fixture("jisu_ticket_documented_sample.json")

    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    database, service = _online_service(settings, responder)
    try:
        result = service.search_trains(
            SEARCH.model_copy(update={"passenger_count": 2}),
            source=ONLINE,
        )
    finally:
        database.dispose()

    assert result.status is ToolStatus.SUCCESS and result.data is not None
    assert [train.train_number for train in result.data.items] == ["G42", "G46"]
    g42, g46 = result.data.items
    # 文档样本缺站码：按本地目录站名映射，不编造站码。
    assert (g42.origin_station.name, g42.origin_station.station_code) == ("杭州东", "HGH")
    assert (g42.destination_station.name, g42.destination_station.station_code) == ("北京南", "VNP")
    assert g42.departure_at == datetime(2026, 12, 25, 9, 26, tzinfo=SHANGHAI_TZ)
    assert g42.arrival_at == datetime(2026, 12, 25, 16, 6, tzinfo=SHANGHAI_TZ)
    assert g42.duration_minutes == 400
    # 文档样本没有 price* 字段：金额缺失保持 null，不填 0。
    assert all(seat.price_fen is None for seat in g42.seats)
    assert [seat.seat_type for seat in g42.seats] == [
        SeatType.BUSINESS_CLASS,
        SeatType.FIRST_CLASS,
        SeatType.SECOND_CLASS,
    ]
    g46_by_type = {seat.seat_type: seat for seat in g46.seats}
    second = g46_by_type[SeatType.SECOND_CLASS]
    assert second.remaining == 0
    assert second.availability is AvailabilityStatus.INSUFFICIENT
    assert second.price_fen is None
    business_g46 = g46_by_type[SeatType.BUSINESS_CLASS]
    assert business_g46.remaining == 1
    assert business_g46.availability is AvailabilityStatus.INSUFFICIENT
    first_g46 = g46_by_type[SeatType.FIRST_CLASS]
    assert first_g46.remaining == 43 and first_g46.availability is AvailabilityStatus.AVAILABLE


def test_online_search_missing_fields_stay_unknown_and_unknown_station_is_deterministic(
    settings,
) -> None:
    record = g2368_record()
    record.update(
        {
            "trainno": "T101",
            "station": "测试站",
            "endstation": "未知站",
            "stationcode": "",
            "endstationcode": "",
            "departstation": "测试站",
            "terminalstation": "未知站",
            "departstationcode": "",
            "terminalstationcode": "",
            "departuretime": "08:00",
            "arrivaltime": "09:00",
            "costtime": "60",
            "pricesw": "100.0",
            "numsw": "3",
            "priceyd": "",
            "numyd": "2",
            "priceed": "-",
            "numed": "无",
        }
    )
    # 商务座有价有量；一等座缺价有量 -> 价格未知；二等座 price '-' + '无' -> 无票。
    payload = make_ticket_payload([record])

    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    database, service = _online_service(settings, responder)
    try:
        first = service.search_trains(SEARCH, source=ONLINE)
        second = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()

    assert first.status is ToolStatus.SUCCESS and first.data is not None
    train = first.data.items[0]
    assert train.origin_station.name == "测试站"
    assert train.destination_station.name == "未知站"
    assert train.origin_station.city == "未知"
    assert train.origin_station.station_code.startswith("JS")
    assert train.origin_station.id == uuid.uuid5(
        uuid.NAMESPACE_URL, "railmind:online:jisu:station:测试站"
    )
    assert second.data is not None
    assert second.data.items[0].origin_station.id == train.origin_station.id
    assert second.data.items[0].candidate_id == train.candidate_id
    by_type = {seat.seat_type: seat for seat in train.seats}
    assert by_type[SeatType.BUSINESS_CLASS].price_fen == 10000
    assert by_type[SeatType.BUSINESS_CLASS].remaining == 3
    assert by_type[SeatType.BUSINESS_CLASS].availability is AvailabilityStatus.AVAILABLE
    assert by_type[SeatType.FIRST_CLASS].price_fen is None
    assert by_type[SeatType.FIRST_CLASS].remaining == 2
    assert by_type[SeatType.FIRST_CLASS].availability is AvailabilityStatus.AVAILABLE
    assert by_type[SeatType.SECOND_CLASS].price_fen is None
    assert by_type[SeatType.SECOND_CLASS].remaining == 0
    assert by_type[SeatType.SECOND_CLASS].availability is AvailabilityStatus.INSUFFICIENT


def test_cross_day_arrival_prefers_costtime_and_falls_back_to_time_order(settings) -> None:
    record = g2368_record()
    record.update(
        {
            "trainno": "D3096",
            "station": "武汉东",
            "endstation": "上海南",
            "stationcode": "WDN",
            "endstationcode": "SNH",
            "departuretime": "22:30",
            "arrivaltime": "06:30",
            "costtime": "-",
            "priceed": "123.4",
            "numed": "3",
        }
    )
    record2 = dict(record)
    record2.update(
        {
            "trainno": "D3097",
            "departuretime": "22:30",
            "arrivaltime": "06:30",
            "costtime": "8小时",
        }
    )
    payload = make_ticket_payload([record, record2])

    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    database, service = _online_service(settings, responder)
    try:
        result = service.search_trains(SEARCH, source=ONLINE)
    finally:
        database.dispose()

    assert result.status is ToolStatus.SUCCESS and result.data is not None
    fallback, costtime = result.data.items
    assert fallback.train_number == "D3096"
    assert fallback.departure_at == datetime(2026, 12, 25, 22, 30, tzinfo=SHANGHAI_TZ)
    # 到发时间回退：06:30 早于 22:30 视为跨日。
    assert fallback.arrival_at == datetime(2026, 12, 26, 6, 30, tzinfo=SHANGHAI_TZ)
    assert fallback.duration_minutes == 480
    second = next(seat for seat in fallback.seats if seat.seat_type is SeatType.SECOND_CLASS)
    assert second.price_fen == 12340
    assert second.availability is AvailabilityStatus.AVAILABLE
    assert costtime.train_number == "D3097"
    assert costtime.duration_minutes == 480
    assert costtime.arrival_at == datetime(2026, 12, 26, 6, 30, tzinfo=SHANGHAI_TZ)


def test_get_details_uses_cached_candidate_calls_line_and_missing_codes_stay_null(
    settings,
) -> None:
    clock_values = [FIXED_NOW]
    requests: list[httpx.Request] = []
    line_payload = line_live_payload()

    def responder(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/train/ticket":
            return httpx.Response(200, json=ticket_live_payload())
        assert request.url.path == "/train/line"
        return httpx.Response(200, json=line_payload)

    database, service = _online_service(
        settings, responder, clock=lambda: clock_values[0]
    )
    try:
        searched = service.search_trains(SEARCH, source=ONLINE)
        assert searched.data is not None
        candidate_id = searched.data.items[0].candidate_id
        clock_values[0] = LATER_NOW
        details = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate_id),
            source=ONLINE,
        )
        missing = service.get_train_details(
            GetTrainDetailsInput(candidate_id=uuid.uuid4()),
            source=ONLINE,
        )
    finally:
        database.dispose()

    assert details.status is ToolStatus.SUCCESS and details.data is not None
    assert details.data.source is ONLINE
    assert details.data.queried_at == LATER_NOW
    assert details.data.train.candidate_id == candidate_id
    assert details.data.train.queried_at == LATER_NOW
    # get_train_details 不带人数输入，按 required_passengers=1 返回基线可用性。
    assert all(seat.required_passengers == 1 for seat in details.data.train.seats)
    second = next(
        seat for seat in details.data.train.seats if seat.seat_type is SeatType.SECOND_CLASS
    )
    assert second.availability is AvailabilityStatus.UNKNOWN
    assert second.remaining is None
    stops = details.data.stops
    assert stops is not None
    assert len(stops) == 12
    assert [stop.sequence for stop in stops] == list(range(1, 13))
    assert [stop.station_name for stop in stops][:5] == [
        "汉口",
        "红安西",
        "麻城北",
        "六安",
        "合肥南",
    ]
    assert stops[-1].station_name == "上海虹桥"
    assert all(stop.station_code is None for stop in stops)
    assert all(stop.day_offset == 0 for stop in stops)
    assert stops[0].arrival_at is None
    assert stops[0].departure_at == datetime(2026, 12, 25, 7, 38, tzinfo=SHANGHAI_TZ)
    assert stops[5].arrival_at == datetime(2026, 12, 25, 10, 45, tzinfo=SHANGHAI_TZ)
    assert stops[5].departure_at == datetime(2026, 12, 25, 10, 47, tzinfo=SHANGHAI_TZ)
    assert stops[-1].arrival_at == datetime(2026, 12, 25, 13, 2, tzinfo=SHANGHAI_TZ)
    assert len(requests) == 2
    line_request = requests[1]
    assert line_request.url.params["trainno"] == "G2368"
    assert line_request.url.params["date"] == "2026-12-25"
    assert missing.status is ToolStatus.NO_RESULT
    assert missing.data is None
    assert missing.error is not None
    assert "重新查询" in missing.error.message


def test_details_line_no_data_keeps_stops_null_and_cross_day_stops_infer_offset(
    settings,
) -> None:
    line_payloads = [
        httpx.Response(200, json={"status": "203", "msg": "没有信息", "result": ""}),
        httpx.Response(
            200,
            json=make_line_payload(
                [
                    {
                        "sequenceno": 1,
                        "station": "武汉东",
                        "arrivaltime": "----",
                        "departuretime": "23:50",
                    },
                    {
                        "sequenceno": 2,
                        "station": "上海南",
                        "arrivaltime": "00:10",
                        "departuretime": "--",
                    },
                ],
                trainno="D3096",
            ),
        ),
    ]

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/train/ticket":
            record = g2368_record()
            record.update(
                {
                    "trainno": "D3096",
                    "station": "武汉东",
                    "endstation": "上海南",
                    "stationcode": "WDN",
                    "endstationcode": "SNH",
                    "departuretime": "23:50",
                    "arrivaltime": "00:10",
                    "costtime": "20",
                }
            )
            return httpx.Response(200, json=make_ticket_payload([record]))
        return line_payloads.pop(0)

    database, service = _online_service(settings, responder)
    try:
        searched = service.search_trains(SEARCH, source=ONLINE)
        assert searched.data is not None
        candidate_id = searched.data.items[0].candidate_id
        no_data = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate_id), source=ONLINE
        )
        cross_day = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate_id), source=ONLINE
        )
    finally:
        database.dispose()

    assert no_data.status is ToolStatus.SUCCESS and no_data.data is not None
    assert no_data.data.stops is None
    assert cross_day.status is ToolStatus.SUCCESS and cross_day.data is not None
    stops = cross_day.data.stops
    assert stops is not None
    assert [stop.day_offset for stop in stops] == [0, 1]
    assert stops[0].departure_at == datetime(2026, 12, 25, 23, 50, tzinfo=SHANGHAI_TZ)
    assert stops[1].arrival_at == datetime(2026, 12, 26, 0, 10, tzinfo=SHANGHAI_TZ)
    assert stops[1].departure_at is None
