from __future__ import annotations

import pytest
from planning_support import city_location, make_leg, sh_dt, station_location

from app.planning.enums import IssueCode
from app.planning.transfer import (
    LocalTransferRelation,
    StationTransferPolicy,
    StationTransferRule,
    TransferWindow,
    check_transfer_pair,
)


def _pair(
    inbound_depart_day: int,
    inbound_depart_hour: int,
    inbound_depart_minute: int,
    inbound_arrive_day: int,
    inbound_arrive_hour: int,
    inbound_arrive_minute: int,
    outbound_depart_day: int,
    outbound_depart_hour: int,
    outbound_depart_minute: int,
    *,
    inbound_origin: str = "VNP",
    hub_in: str = "HKN",
    hub_out: str = "HKN",
    outbound_destination: str = "AOH",
):
    inbound = make_leg(
        inbound_origin,
        hub_in,
        sh_dt(inbound_depart_day, inbound_depart_hour, inbound_depart_minute),
        sh_dt(inbound_arrive_day, inbound_arrive_hour, inbound_arrive_minute),
        position=1,
        train_number="D1",
    )
    outbound = make_leg(
        hub_out,
        outbound_destination,
        sh_dt(outbound_depart_day, outbound_depart_hour, outbound_depart_minute),
        sh_dt(outbound_depart_day, outbound_depart_hour + 2, outbound_depart_minute),
        position=2,
        train_number="G2",
    )
    return inbound, outbound


@pytest.mark.parametrize(
    ("wait_minute", "expected_code"),
    [
        (29, IssueCode.TRANSFER_WAIT_TOO_SHORT),
        (30, None),
        (180, None),
        (181, IssueCode.TRANSFER_WAIT_TOO_LONG),
    ],
)
def test_default_transfer_window_includes_30_and_180_endpoints(
    wait_minute: int,
    expected_code: IssueCode | None,
) -> None:
    inbound, outbound = _pair(25, 7, 0, 25, 10, 0, 25, 10 + wait_minute // 60, wait_minute % 60)
    policy = StationTransferPolicy()
    assert policy.window_for("HKN") == TransferWindow(min_minutes=30, max_minutes=180)
    result = check_transfer_pair(inbound, outbound, policy)
    assert result.code is expected_code
    assert result.ok is (expected_code is None)
    assert result.wait_minutes == wait_minute
    assert result.window == TransferWindow(30, 180)
    if expected_code is IssueCode.TRANSFER_WAIT_TOO_SHORT:
        assert "不足" in (result.message or "")
    if expected_code is IssueCode.TRANSFER_WAIT_TOO_LONG:
        assert "超过" in (result.message or "")


def test_stricter_verified_station_rule_overrides_default_and_unverified_is_ignored() -> None:
    strict = StationTransferRule(
        station_code="hkn",
        min_minutes=45,
        max_minutes=120,
        verified=True,
        description="测试站规",
    )
    policy = StationTransferPolicy(station_rules=[strict])
    assert policy.window_for("HKN") == TransferWindow(min_minutes=45, max_minutes=120)
    assert policy.window_for("AOH") == TransferWindow(min_minutes=30, max_minutes=180)

    for wait_minute, expected in (
        (44, IssueCode.TRANSFER_WAIT_TOO_SHORT),
        (45, None),
        (120, None),
        (121, IssueCode.TRANSFER_WAIT_TOO_LONG),
    ):
        inbound, outbound = _pair(
            25,
            7,
            0,
            25,
            10,
            0,
            25,
            10 + wait_minute // 60,
            wait_minute % 60,
        )
        assert check_transfer_pair(inbound, outbound, policy).code is expected

    unverified = StationTransferPolicy(
        station_rules=[
            StationTransferRule(station_code="HKN", min_minutes=45, max_minutes=120, verified=False)
        ]
    )
    assert unverified.window_for("HKN") == TransferWindow(min_minutes=30, max_minutes=180)

    with pytest.raises(ValueError, match="交集"):
        StationTransferPolicy(
            station_rules=[
                StationTransferRule(station_code="HKN", min_minutes=200, max_minutes=300)
            ]
        )
    with pytest.raises(ValueError):
        StationTransferRule(station_code="HKN", min_minutes=60, max_minutes=30)


def test_transfer_requires_exact_same_station_not_same_city_and_valid_time_order() -> None:
    inbound, outbound = _pair(25, 7, 0, 25, 10, 0, 25, 10, 30, hub_in="HKN", hub_out="WHN")
    result = check_transfer_pair(inbound, outbound, StationTransferPolicy())
    assert result.code is IssueCode.TRANSFER_STATION_MISMATCH
    assert result.ok is False
    assert result.wait_minutes is None
    assert "同一车站" in (result.message or "")

    inbound, outbound = _pair(25, 7, 0, 25, 22, 0, 25, 10, 0)
    result = check_transfer_pair(inbound, outbound, StationTransferPolicy())
    assert result.code is IssueCode.INVALID_TIME_ORDER
    assert result.ok is False
    assert result.wait_minutes is None


def test_cross_midnight_transfer_wait_uses_full_dated_times() -> None:
    policy = StationTransferPolicy()
    for hour, minute, expected in (
        (0, 20, IssueCode.TRANSFER_WAIT_TOO_SHORT),
        (0, 25, None),
        (2, 55, None),
        (2, 56, IssueCode.TRANSFER_WAIT_TOO_LONG),
    ):
        inbound = make_leg(
            "BXP",
            "HKN",
            sh_dt(25, 23, 0),
            sh_dt(25, 23, 55),
            position=1,
            train_number="D1",
        )
        outbound = make_leg(
            "HKN",
            "AOH",
            sh_dt(26, hour, minute),
            sh_dt(26, hour + 2, minute),
            position=2,
            train_number="G2",
        )
        result = check_transfer_pair(inbound, outbound, policy)
        assert result.code is expected, (hour, minute)
    inbound = make_leg(
        "BXP", "HKN", sh_dt(25, 23, 0), sh_dt(25, 23, 50), position=1, train_number="D1"
    )
    outbound = make_leg(
        "HKN", "AOH", sh_dt(26, 0, 20), sh_dt(26, 2, 20), position=2, train_number="G2"
    )
    result = check_transfer_pair(inbound, outbound, policy)
    assert result.code is None
    assert result.wait_minutes == 30


def test_local_transfer_relation_is_deterministic_and_capped_at_three_hubs() -> None:
    relation = LocalTransferRelation()
    beijing_shanghai = relation.candidates(city_location("北京"), city_location("上海"))
    assert [hub.station_code for hub in beijing_shanghai] == ["HKN", "WHN"]
    assert [hub.station_name for hub in beijing_shanghai] == ["汉口", "武汉"]
    assert relation.candidates(city_location("北京"), city_location("上海")) == beijing_shanghai
    changsha_shenzhen = relation.candidates(city_location("长沙"), city_location("深圳"))
    assert [hub.station_code for hub in changsha_shenzhen] == ["GZQ", "IZQ"]
    xian_chongqing = relation.candidates(city_location("西安"), city_location("重庆"))
    assert [hub.station_code for hub in xian_chongqing] == ["ICW"]
    assert relation.candidates(city_location("武汉"), city_location("上海")) == []
    assert relation.candidates(station_location("BXP"), station_location("AOH")) == [
        hub for hub in beijing_shanghai if hub.station_code in {"HKN", "WHN"}
    ]

    custom_stations = {
        "A1": ("甲一", "甲城"),
        "B1": ("乙一", "乙城"),
        "H1": ("中一", "中城"),
        "H2": ("中二", "中城"),
        "H3": ("中三", "中城"),
        "H4": ("中四", "中城"),
        "H5": ("中五", "中城"),
    }
    edges = [("A1", "H1"), ("A1", "H2"), ("A1", "H3"), ("A1", "H4"), ("A1", "H5")]
    edges += [("H1", "B1"), ("H2", "B1"), ("H3", "B1"), ("H4", "B1"), ("H5", "B1")]
    custom = LocalTransferRelation(edges=edges, stations=custom_stations)
    hubs = custom.candidates(city_location("甲城"), city_location("乙城"))
    assert [hub.station_code for hub in hubs] == ["H1", "H2", "H3"]
