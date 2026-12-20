"""本地模拟铁路固定车次计划与经停定义。"""

from __future__ import annotations

from app.railway.catalog import ScheduleDef, _sched, _seat, _stop
from app.railway.enums import SeatType

_G2368_STOPS = (
    _stop("汉口", departure_time="07:38", station_code="HKN"),
    _stop("红安西", arrival_time="08:07", departure_time="08:09"),
    _stop("麻城北", arrival_time="08:24", departure_time="08:31"),
    _stop("六安", arrival_time="09:19", departure_time="09:22"),
    _stop("合肥南", arrival_time="09:46", departure_time="09:52"),
    _stop("南京南", arrival_time="10:45", departure_time="10:47", station_code="NKH"),
    _stop("镇江", arrival_time="11:15", departure_time="11:21"),
    _stop("常州", arrival_time="11:48", departure_time="11:51"),
    _stop("无锡", arrival_time="12:05", departure_time="12:07"),
    _stop("苏州", arrival_time="12:23", departure_time="12:25"),
    _stop("昆山南", arrival_time="12:37", departure_time="12:39"),
    _stop("上海虹桥", arrival_time="13:02", departure_time="13:02", station_code="AOH"),
)

_G531_STOPS = (
    _stop("北京南", departure_time="06:08", station_code="VNP"),
    _stop("天津南", arrival_time="06:39", departure_time="06:41"),
    _stop("德州东", arrival_time="07:21", departure_time="07:23"),
    _stop("泰安", arrival_time="07:57", departure_time="07:59"),
    _stop("曲阜东", arrival_time="08:18", departure_time="08:20"),
    _stop("徐州东", arrival_time="08:55", departure_time="08:57"),
    _stop("宿州东", arrival_time="09:15", departure_time="09:30"),
    _stop("蚌埠南", arrival_time="09:52", departure_time="09:54"),
    _stop("滁州", arrival_time="10:21", departure_time="10:23"),
    _stop("南京南", arrival_time="10:42", departure_time="10:45", station_code="NKH"),
    _stop("无锡东", arrival_time="11:27", departure_time="11:29"),
    _stop("昆山南", arrival_time="11:46", departure_time="11:48"),
    _stop("上海虹桥", arrival_time="12:04", departure_time="12:04", station_code="AOH"),
)

_G814_STOPS = (
    _stop("杭州东", departure_time="06:50", station_code="HGH"),
    _stop("德清", arrival_time="07:03", departure_time="07:05"),
    _stop("宜兴", arrival_time="07:30", departure_time="07:32"),
    _stop("溧阳", arrival_time="07:43", departure_time="07:45"),
    _stop("溧水", arrival_time="08:01", departure_time="08:03"),
    _stop("南京南", arrival_time="08:19", departure_time="08:22", station_code="NKH"),
    _stop("滁州", arrival_time="08:40", departure_time="08:45"),
    _stop("宿州东", arrival_time="09:31", departure_time="09:33"),
    _stop("枣庄", arrival_time="10:05", departure_time="10:18"),
    _stop("曲阜东", arrival_time="10:42", departure_time="10:45"),
    _stop("济南西", arrival_time="11:18", departure_time="11:20"),
    _stop("德州东", arrival_time="11:44", departure_time="11:46"),
    _stop("沧州西", arrival_time="12:12", departure_time="12:14"),
    _stop("北京南", arrival_time="13:07", departure_time="13:07", station_code="VNP"),
)

_D3058_STOPS = (
    _stop("成都东", departure_time="06:10", station_code="ICW"),
    _stop("遂宁", arrival_time="07:08", departure_time="07:13"),
    _stop("潼南", arrival_time="07:40", departure_time="07:43"),
    _stop("合川", arrival_time="08:06", departure_time="08:09"),
    _stop("重庆北", arrival_time="08:34", departure_time="08:38", station_code="CUW"),
)

_G6201_STOPS = (
    _stop("广州南", departure_time="07:00", station_code="IZQ"),
    _stop("虎门", arrival_time="07:17", departure_time="07:19"),
    _stop("深圳北", arrival_time="07:36", departure_time="07:36", station_code="IOQ"),
)

_D3096_STOPS = (
    _stop("武汉东", departure_time="22:30", station_code="WDN"),
    _stop("合肥南", day_offset=1, arrival_time="01:10", departure_time="01:20"),
    _stop("南京南", day_offset=1, arrival_time="02:40", departure_time="02:50", station_code="NKH"),
    _stop("上海南", day_offset=1, arrival_time="06:30", station_code="SNH"),
)

SCHEDULES: tuple[ScheduleDef, ...] = (
    # 武汉 ↔ 上海（含演示车次 G2368 与跨午夜 D3096）
    _sched(
        "G2368",
        "HKN",
        "AOH",
        "07:38",
        "13:02",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 20, 5, 114500),
            _seat(SeatType.FIRST_CLASS, 60, 11, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 2, 37100),
            _seat(SeatType.NO_SEAT, 50, None, 37100),
        ),
        stops=_G2368_STOPS,
    ),
    _sched(
        "G1022",
        "WHN",
        "AOH",
        "09:00",
        "13:45",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, None, None),
            _seat(SeatType.FIRST_CLASS, 50, 0, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 20, 37100),
        ),
    ),
    _sched(
        "D3012",
        "WDN",
        "SNH",
        "08:15",
        "14:20",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 8, 42000),
            _seat(SeatType.SECOND_CLASS, 80, 30, 26000),
            _seat(SeatType.NO_SEAT, 20, 15, 26000),
        ),
    ),
    _sched(
        "D3096",
        "WDN",
        "SNH",
        "22:30",
        "06:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 12, 24000),
            _seat(SeatType.SOFT_SLEEPER, 20, 4, 52000),
            _seat(SeatType.HARD_SLEEPER, 30, None, 30000),
        ),
        stops=_D3096_STOPS,
    ),
    _sched(
        "G2369",
        "AOH",
        "HKN",
        "14:30",
        "20:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 15, 6, 114500),
            _seat(SeatType.FIRST_CLASS, 50, 12, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 25, 37100),
        ),
    ),
    _sched(
        "D3011",
        "SNH",
        "WDN",
        "21:00",
        "05:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, None, 42000),
            _seat(SeatType.SECOND_CLASS, 80, 16, 26000),
            _seat(SeatType.SOFT_SLEEPER, 18, 3, 48000),
        ),
    ),
    # 北京 ↔ 上海 / 杭州 / 武汉
    _sched(
        "G531",
        "VNP",
        "AOH",
        "06:08",
        "12:04",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 15, 5, 120000),
            _seat(SeatType.FIRST_CLASS, 60, 9, 62000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 39000),
        ),
        stops=_G531_STOPS,
    ),
    _sched(
        "G101",
        "VNP",
        "AOH",
        "08:00",
        "12:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 50, 15, 62000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 39000),
        ),
    ),
    _sched(
        "D701",
        "BJP",
        "SHH",
        "21:00",
        "09:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 24, 5, 68000),
            _seat(SeatType.HARD_SLEEPER, 40, 18, 42000),
            _seat(SeatType.HARD_SEAT, 80, 50, 18000),
        ),
    ),
    _sched(
        "G814",
        "HGH",
        "VNP",
        "06:50",
        "13:07",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 12, 4, 135000),
            _seat(SeatType.FIRST_CLASS, 50, 10, 70000),
            _seat(SeatType.SECOND_CLASS, 100, 28, 45000),
            _seat(SeatType.NO_SEAT, 50, None, 45000),
        ),
        stops=_G814_STOPS,
    ),
    _sched(
        "Z10",
        "HZH",
        "BJP",
        "18:30",
        "09:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 20, 2, 56000),
            _seat(SeatType.HARD_SLEEPER, 40, 12, 32000),
            _seat(SeatType.HARD_SEAT, 60, 40, 16000),
        ),
    ),
    _sched(
        "G501",
        "BXP",
        "WHN",
        "08:00",
        "12:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 12, 5, 105000),
            _seat(SeatType.FIRST_CLASS, 60, 14, 54000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 33000),
        ),
    ),
    _sched(
        "D901",
        "BXP",
        "HKN",
        "21:00",
        "06:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 20, 6, 50000),
            _seat(SeatType.HARD_SLEEPER, 40, 16, 28000),
            _seat(SeatType.SECOND_CLASS, 80, None, 26000),
        ),
    ),
    # 广州 ↔ 深圳 / 长沙，以及杭州 ↔ 上海
    _sched(
        "G6201",
        "IZQ",
        "IOQ",
        "07:00",
        "07:36",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 20, 8000),
            _seat(SeatType.SECOND_CLASS, 100, 60, 5000),
        ),
        stops=_G6201_STOPS,
    ),
    _sched(
        "V1231",
        "GZQ",
        "BJQ",
        "05:31",
        "08:30",
        inventory=(
            _seat(SeatType.HARD_SEAT, 80, 30, 12000),
            _seat(SeatType.NO_SEAT, 40, 10, 12000),
        ),
    ),
    _sched(
        "C7001",
        "GZQ",
        "BJQ",
        "08:10",
        "09:40",
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 22, 6500),
            _seat(SeatType.NO_SEAT, 30, None, 6500),
        ),
    ),
    _sched(
        "G6001",
        "CWQ",
        "IZQ",
        "08:00",
        "10:30",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 3, 52000),
            _seat(SeatType.FIRST_CLASS, 40, 10, 28000),
            _seat(SeatType.SECOND_CLASS, 100, 45, 17000),
        ),
    ),
    _sched(
        "Z201",
        "CSQ",
        "GZQ",
        "23:00",
        "05:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 18, 4, 26000),
            _seat(SeatType.HARD_SLEEPER, 36, 14, 15000),
            _seat(SeatType.HARD_SEAT, 60, 28, 8000),
        ),
    ),
    _sched(
        "G6002",
        "IZQ",
        "CWQ",
        "18:00",
        "20:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 8, 28000),
            _seat(SeatType.SECOND_CLASS, 100, 30, 17000),
        ),
    ),
    _sched(
        "G7301",
        "HGH",
        "AOH",
        "07:30",
        "08:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 9, 15000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 9000),
        ),
    ),
    # 南京 ↔ 上海 / 郑州 ↔ 西安
    _sched(
        "G7001",
        "NKH",
        "AOH",
        "08:00",
        "09:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 12, 20000),
            _seat(SeatType.SECOND_CLASS, 100, 50, 12000),
        ),
    ),
    _sched(
        "D5401",
        "NJH",
        "SHH",
        "21:30",
        "00:10",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 16, 4, 22000),
            _seat(SeatType.SECOND_CLASS, 80, 20, 11000),
            _seat(SeatType.NO_SEAT, 30, 10, 11000),
        ),
    ),
    _sched(
        "G2001",
        "ZAF",
        "EAY",
        "08:00",
        "10:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 4, 65000),
            _seat(SeatType.FIRST_CLASS, 40, 11, 35000),
            _seat(SeatType.SECOND_CLASS, 100, 30, 22000),
        ),
    ),
    _sched(
        "K601",
        "ZZF",
        "XAY",
        "22:00",
        "05:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 18, 2, 28000),
            _seat(SeatType.HARD_SLEEPER, 40, 15, 16000),
            _seat(SeatType.HARD_SEAT, 80, 40, 9000),
            _seat(SeatType.NO_SEAT, 40, None, 9000),
        ),
    ),
    # 成都 ↔ 重庆 / 西安 → 成都
    _sched(
        "D3058",
        "ICW",
        "CUW",
        "06:10",
        "08:34",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 10, 16000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 9600),
            _seat(SeatType.NO_SEAT, 40, None, 9600),
        ),
        stops=_D3058_STOPS,
    ),
    _sched(
        "G8501",
        "ICW",
        "CUW",
        "09:00",
        "10:20",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 3, 42000),
            _seat(SeatType.FIRST_CLASS, 40, 12, 22000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 14000),
        ),
    ),
    _sched(
        "C6001",
        "CNW",
        "CXW",
        "15:00",
        "16:30",
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 24, 11000),
            _seat(SeatType.NO_SEAT, 30, 5, 11000),
        ),
    ),
    _sched(
        "D3057",
        "CUW",
        "ICW",
        "22:00",
        "00:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 7, 16000),
            _seat(SeatType.SECOND_CLASS, 80, 21, 9600),
            _seat(SeatType.SOFT_SLEEPER, 16, None, 20000),
        ),
    ),
    _sched(
        "G2002",
        "EAY",
        "ICW",
        "09:00",
        "12:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 13, 38000),
            _seat(SeatType.SECOND_CLASS, 100, 36, 24000),
        ),
    ),
)
