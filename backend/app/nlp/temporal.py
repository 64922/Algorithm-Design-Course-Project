"""相对日期与到发时段归一化（按会话时间与 Asia/Shanghai）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from app.nlp.chinese_numbers import _cn_small_number

SHANGHAI_TZ_NAME = "Asia/Shanghai"
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
            "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}

@dataclass(frozen=True)
class DateMatch:
    raw: str
    start: int
    end: int
    value: date
    is_past: bool
    role_hint: Literal["DEPARTURE", "RETURN", "UNKNOWN"] = "UNKNOWN"


@dataclass(frozen=True)
class DateIssue:
    code: str
    message: str
    start: int
    end: int


_ISO_DATE_RE = re.compile(
    r"(?P<y>\d{4})\s*(?:[-/年])\s*(?P<m>\d{1,2})\s*(?:[-/月])\s*(?P<d>\d{1,2})\s*[日号]?"
)
_MONTH_DAY_RE = re.compile(r"(?<!\d)(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*[日号]")
_REL_DAY_RE = re.compile(r"大后天|后天|明天|明日|今天|今日|昨天|昨日|前天")
_WEEKDAY_RE = re.compile(
    r"(?P<prefix>本|这|下)?(?:个)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天1-7])"
)
_WEEKEND_RE = re.compile(r"(?P<prefix>本|这|下)?周末")
_REL_OFFSETS = {
    "今天": 0,
    "今日": 0,
    "明天": 1,
    "明日": 1,
    "后天": 2,
    "大后天": 3,
    "昨天": -1,
    "昨日": -1,
    "前天": -2,
}


def extract_dates(text: str, session_time: datetime) -> tuple[list[DateMatch], list[DateIssue]]:
    today = session_time.date()
    candidates: list[tuple[int, int, int, DateMatch | DateIssue]] = []
    for match in _ISO_DATE_RE.finditer(text):
        try:
            value = date(int(match.group("y")), int(match.group("m")), int(match.group("d")))
        except ValueError:
            candidates.append((
                match.start(), match.end(), 0,
                DateIssue("INVALID_DATE", "日期不合法", match.start(), match.end()),
            ))
            continue
        candidates.append((
            match.start(), match.end(), 0,
            DateMatch(match.group(0), match.start(), match.end(), value, value < today),
        ))
    for match in _MONTH_DAY_RE.finditer(text):
        try:
            value = date(today.year, int(match.group("m")), int(match.group("d")))
        except ValueError:
            candidates.append((
                match.start(), match.end(), 1,
                DateIssue("INVALID_DATE", "日期不合法", match.start(), match.end()),
            ))
            continue
        candidates.append((
            match.start(), match.end(), 1,
            DateMatch(match.group(0), match.start(), match.end(), value, value < today),
        ))
    for match in _REL_DAY_RE.finditer(text):
        value = today + timedelta(days=_REL_OFFSETS[match.group(0)])
        candidates.append((
            match.start(), match.end(), 2,
            DateMatch(match.group(0), match.start(), match.end(), value, value < today),
        ))
    for match in _WEEKDAY_RE.finditer(text):
        prefix = match.group("prefix")
        target = _WEEKDAY[match.group("wd")]
        if prefix == "下":
            monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
            value = monday + timedelta(days=target)
        elif prefix in {"本", "这"}:
            monday = today - timedelta(days=today.weekday())
            value = monday + timedelta(days=target)
        else:
            ahead = (target - today.weekday()) % 7
            value = today + timedelta(days=ahead)
        candidates.append((
            match.start(), match.end(), 2,
            DateMatch(match.group(0), match.start(), match.end(), value, value < today),
        ))
    for match in _WEEKEND_RE.finditer(text):
        ahead = (5 - today.weekday()) % 7
        value = today + timedelta(days=ahead)
        if match.group("prefix") == "下":
            value += timedelta(days=7)
        candidates.append((
            match.start(), match.end(), 2,
            DateMatch(match.group(0), match.start(), match.end(), value, value < today),
        ))

    occupied: list[tuple[int, int]] = []
    dates: list[DateMatch] = []
    issues: list[DateIssue] = []
    for start, end, _priority, item in sorted(
        candidates, key=lambda entry: (entry[0], -(entry[1] - entry[0]), entry[2])
    ):
        if any(start < used_end and end > used_start for used_start, used_end in occupied):
            continue
        occupied.append((start, end))
        if isinstance(item, DateMatch):
            dates.append(item)
        else:
            issues.append(item)
    dates.sort(key=lambda item: item.start)
    issues.sort(key=lambda item: item.start)
    return dates, issues


@dataclass(frozen=True)
class TimeMatch:
    raw: str
    start: int
    end: int
    direction: Literal["DEPARTURE", "ARRIVAL"]
    kind: Literal["after", "before", "period", "exact"]
    value: str | None
    after: str | None
    before: str | None
    period: str | None


_PERIOD_BOUNDS: dict[str, tuple[str, str]] = {
    "凌晨": ("00:00", "06:00"),
    "早上": ("06:00", "12:00"),
    "上午": ("06:00", "12:00"),
    "中午": ("12:00", "14:00"),
    "下午": ("12:00", "18:00"),
    "晚上": ("18:00", "23:59"),
}
_CN_NUM_CHARS = "零〇一二两三四五六七八九十"
_CLOCK_RE = re.compile(
    rf"(?P<period>上午|早上|凌晨|中午|下午|晚上)?\s*"
    rf"(?P<hour>\d{{1,2}}|[{_CN_NUM_CHARS}]{{1,3}})\s*[点时]"
    rf"(?P<minute>半|一刻|三刻|[{_CN_NUM_CHARS}\d]{{1,2}}分?)?"
    rf"\s*(?P<rel>以后|之后|之前|以前|后|前)?"
)
_COLON_TIME_RE = re.compile(
    r"(?P<period>上午|早上|凌晨|中午|下午|晚上)?\s*"
    r"(?P<hour>\d{1,2})[:：](?P<minute>\d{2})\s*(?P<rel>以后|之后|之前|以前|后|前)?"
)
_PERIOD_RE = re.compile(r"上午|早上|凌晨|中午|下午|晚上")


def _format_time(hour: int, minute: int) -> str | None:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _parse_clock(
    text: str, match: re.Match[str], *, colon: bool = False
) -> tuple[str | None, str | None]:
    period = match.group("period")
    hour_raw = match.group("hour")
    hour = _cn_small_number(hour_raw) if not hour_raw.isdigit() else int(hour_raw)
    if hour is None:
        return None, period
    minute_raw = match.group("minute") or ""
    if colon:
        minute = int(minute_raw)
    elif minute_raw == "半":
        minute = 30
    elif minute_raw == "一刻":
        minute = 15
    elif minute_raw == "三刻":
        minute = 45
    elif minute_raw:
        cleaned = minute_raw.removesuffix("分")
        parsed = _cn_small_number(cleaned)
        if parsed is None:
            return None, period
        minute = parsed
    else:
        minute = 0
    if period in {"下午", "晚上"} and hour < 12:
        hour += 12
    elif period == "中午" and hour < 12 and hour != 11:
        hour += 12
    elif period == "凌晨" and hour == 12:
        hour = 0
    return _format_time(hour, minute), period


@dataclass(frozen=True)
class RelativeTimeShift:
    direction: Literal["LATER", "EARLIER"]
    minutes: int
    target_segment: Literal["RETURN", "OUTBOUND", "SEGMENTS"]
    raw: str
    start: int
    end: int


_RELATIVE_SHIFT_RE = re.compile(
    r"(?P<direction>推迟|延后|顺延|后移|提前|提早|早|晚)\s*"
    r"(?P<amount>"
    r"(?:\d{1,3}|[零一二两三四五六七八九十]{1,3})\s*(?:个)?\s*(?:半)?\s*(?:小时|分钟|分)"
    r"|半个?小时|一刻钟)"
)
_LATER_WORDS = {"推迟", "延后", "顺延", "后移", "晚"}


def _relative_shift_minutes(amount: str) -> int | None:
    cleaned = re.sub(r"\s+", "", amount)
    if cleaned == "一刻钟":
        return 15
    if cleaned in {"半小时", "半个小时"}:
        return 30
    match = re.fullmatch(r"(.+?)(?:个)?(半)?(小时|分钟|分)", cleaned)
    if match is None:
        return None
    number_text, half, unit = match.groups()
    number = int(number_text) if number_text.isdigit() else _cn_small_number(number_text)
    if number is None:
        return None
    minutes = number * (60 if unit == "小时" else 1)
    if half is not None and unit == "小时":
        minutes += 30
    return minutes if 1 <= minutes <= 1440 else None


def _relative_clause(text: str, start: int, end: int) -> str:
    left = start
    while left > 0 and text[left - 1] not in "，,。；;！!？?\n":
        left -= 1
    right = end
    while right < len(text) and text[right] not in "，,。；;！!？?\n":
        right += 1
    return text[left:right]


def extract_relative_time_shift(text: str) -> RelativeTimeShift | None:
    match = _RELATIVE_SHIFT_RE.search(text)
    if match is None:
        return None
    minutes = _relative_shift_minutes(match.group("amount"))
    if minutes is None:
        return None
    clause = _relative_clause(text, match.start(), match.end())
    return_target = re.search(r"返程|回程|回来|返回", clause) is not None
    outbound_target = "去程" in clause
    if return_target and not outbound_target:
        target: Literal["RETURN", "OUTBOUND", "SEGMENTS"] = "RETURN"
    elif outbound_target and not return_target:
        target = "OUTBOUND"
    else:
        target = "SEGMENTS"
    direction: Literal["LATER", "EARLIER"] = (
        "LATER" if match.group("direction") in _LATER_WORDS else "EARLIER"
    )
    return RelativeTimeShift(
        direction=direction,
        minutes=minutes,
        target_segment=target,
        raw=match.group(0),
        start=match.start(),
        end=match.end(),
    )


def extract_times(text: str) -> list[TimeMatch]:
    matches: list[TimeMatch] = []
    occupied: list[tuple[int, int]] = []

    def consume_arrival(start: int, end: int) -> tuple[int, Literal["DEPARTURE", "ARRIVAL"]]:
        tail = text[end:]
        for token in ("到达", "抵达", "到"):
            if tail.startswith(token):
                return end + len(token), "ARRIVAL"
        head = text[max(0, start - 3):start]
        if "到达" in head or "抵达" in head:
            return end, "ARRIVAL"
        return end, "DEPARTURE"

    for regex, colon in ((_COLON_TIME_RE, True), (_CLOCK_RE, False)):
        for match in regex.finditer(text):
            if (
                not colon
                and match.group("hour") == "一"
                and not match.group("minute")
                and match.start() > 0
                and text[match.start() - 1] in "早晚推迟延后顺移前"
            ):
                # “晚一点/早一点”等模糊表达不解析成 01:00 时间窗。
                continue
            if any(
                match.start() < used_end and match.end() > used_start
                for used_start, used_end in occupied
            ):
                continue
            clock, period = _parse_clock(text, match, colon=colon)
            if clock is None:
                continue
            rel = match.group("rel") or ""
            end = match.end()
            end, direction = consume_arrival(match.start(), end)
            if rel in {"以后", "之后", "后"}:
                kind: Literal["after", "before", "period", "exact"] = "after"
                after, before = clock, None
            elif rel in {"之前", "以前", "前"}:
                kind = "before"
                after, before = None, clock
            else:
                kind = "exact"
                after, before = clock, clock
            matches.append(TimeMatch(
                raw=text[match.start():end], start=match.start(), end=end,
                direction=direction, kind=kind, value=clock,
                after=after, before=before, period=period,
            ))
            occupied.append((match.start(), end))

    for match in _PERIOD_RE.finditer(text):
        if any(
            match.start() < used_end and match.end() > used_start
            for used_start, used_end in occupied
        ):
            continue
        period = match.group(0)
        after_bound, before_bound = _PERIOD_BOUNDS[period]
        trailing = text[match.end(): match.end() + 3]
        period_direction: Literal["DEPARTURE", "ARRIVAL"] = (
            "ARRIVAL" if re.search(r"到|到达|抵达", trailing) else "DEPARTURE"
        )
        matches.append(TimeMatch(
            raw=text[match.start():match.end()], start=match.start(), end=match.end(),
            direction=period_direction, kind="period", value=None,
            after=after_bound, before=before_bound, period=period,
        ))
        occupied.append((match.start(), match.end()))
    matches.sort(key=lambda item: item.start)
    return matches
