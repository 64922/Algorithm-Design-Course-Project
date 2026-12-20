"""中文人数与预算金额归一化。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.nlp.chinese_numbers import _cn_small_number, chinese_to_number
from app.nlp.schemas import BudgetValue
from app.nlp.temporal import DateIssue


@dataclass(frozen=True)
class CountMatch:
    raw: str
    start: int
    end: int
    value: int


_COUNT_PATTERNS = (
    re.compile(r"一家(?P<n>[一二两三四五六七八九十\d])口"),
    re.compile(r"(?P<n1>[一二两三四五六\d])大(?P<n2>[一二两三四五六\d])小"),
    re.compile(r"俩人?"),
    re.compile(r"(?<!每)(?P<n>[一二两三四五六七八九十\d]+)\s*个?\s*(?:人|位(?:乘客)?|名乘客|口人)"),
)


def extract_passenger_counts(text: str) -> list[CountMatch]:
    found: list[CountMatch] = []
    for pattern_index, pattern in enumerate(_COUNT_PATTERNS):
        for match in pattern.finditer(text):
            if any(match.start() < item.end and match.end() > item.start for item in found):
                continue
            if pattern_index == 0:
                value = _cn_small_number(match.group("n"))
            elif pattern_index == 1:
                left = _cn_small_number(match.group("n1"))
                right = _cn_small_number(match.group("n2"))
                value = None if left is None or right is None else left + right
            elif pattern_index == 2:
                value = 2
            else:
                value = _cn_small_number(match.group("n"))
            if value is None:
                continue
            found.append(CountMatch(match.group(0), match.start(), match.end(), value))
    found.sort(key=lambda item: item.start)
    return found


@dataclass(frozen=True)
class BudgetMatch:
    raw: str
    start: int
    end: int
    value: BudgetValue
    issue: DateIssue | None = field(default=None)


_AMOUNT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿]+)\s*"
    r"(?P<unit>元|块钱|块|万|千)?"
)
_BUDGET_BEFORE_CUES = (
    "预算", "最多", "不超过", "别超过", "控制在", "上限", "大概", "大约", "差不多",
    "一共", "总共", "合计", "总计", "每人", "每个人", "人均", "花", "只要",
)
_STRONG_BARE_CUES = (
    "预算", "一共", "总共", "合计", "总计", "每人", "每个人", "人均",
    "最多", "不超过", "别超过", "控制在", "上限",
)


def _decimal_to_fen(yuan: Decimal) -> int | None:
    try:
        fen = (yuan * Decimal(100)).quantize(Decimal("1"))
    except InvalidOperation:
        return None
    if fen != yuan * Decimal(100):
        return None
    return int(fen)


def extract_budget(
    text: str,
    *,
    masked_spans: list[tuple[int, int]],
    passenger_count: int | None,
) -> BudgetMatch | None:
    candidates: list[tuple[int, re.Match[str], int, bool]] = []
    for match in _AMOUNT_RE.finditer(text):
        start, end = match.start(), match.end()
        if any(start < used_end and end > used_start for used_start, used_end in masked_spans):
            continue
        num_raw = match.group("num")
        unit = match.group("unit") or ""
        try:
            if num_raw[0].isdigit():
                amount = Decimal(num_raw)
            else:
                parsed = chinese_to_number(num_raw)
                if parsed is None:
                    continue
                amount = parsed
        except (InvalidOperation, IndexError):
            continue
        explicit = unit in {"元", "块", "块钱"}
        if num_raw[0].isdigit() and unit in {"万", "千"}:
            amount *= Decimal(10000 if unit == "万" else 1000)
            explicit = True
        before = text[max(0, start - 12):start]
        after = text[end: min(len(text), end + 6)]
        has_before_cue = any(cue in before for cue in _BUDGET_BEFORE_CUES)
        has_after_cue = any(cue in after for cue in ("左右", "以内", "以下", "之内", "封顶"))
        strong_bare = any(cue in before for cue in _STRONG_BARE_CUES) or has_after_cue
        if not explicit and not (strong_bare and amount >= 1):
            continue
        fen = _decimal_to_fen(amount)
        if fen is None:
            candidates.append((
                start, match, -1, explicit,
            ))
            continue
        del has_before_cue
        candidates.append((start, match, fen, explicit))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (0 if item[3] else 1, item[0]))
    start, match, fen, _explicit = candidates[0]
    if fen is None or fen <= 0:
        return BudgetMatch(
            raw=match.group(0),
            start=start,
            end=match.end(),
            value=BudgetValue(
                spoken_amount_fen=0, basis="UNKNOWN", scope="UNKNOWN", constraint="UNKNOWN"
            ),
            issue=DateIssue(
                "BUDGET_INVALID", "金额不合法或不是有效的分的整数倍", start, match.end()
            ),
        )
    end = match.end()
    before = text[max(0, start - 12):start]
    basis_positions: list[tuple[int, str]] = []
    for cue in ("每个人", "每人", "人均", "一个人", "一人", "每位"):
        pos = before.rfind(cue)
        if pos >= 0:
            basis_positions.append((pos + len(cue), "PER_PERSON"))
    for cue in ("总预算", "一共", "总共", "合计", "总计", "总额", "一起"):
        pos = before.rfind(cue)
        if pos >= 0:
            basis_positions.append((pos + len(cue), "TOTAL"))
    basis: Literal["PER_PERSON", "TOTAL", "UNKNOWN"] = "UNKNOWN"
    if basis_positions:
        basis_positions.sort(reverse=True)
        basis = basis_positions[0][1]  # type: ignore[assignment]
    scope: Literal["FULL_TRIP", "PER_SEGMENT", "UNKNOWN"] = "UNKNOWN"
    if re.search(r"每段|单段|分段|这一程", text):
        scope = "PER_SEGMENT"
    elif re.search(r"全程|往返|来回|整个行程|总预算|旅行预算", text):
        scope = "FULL_TRIP"
    constraint: Literal["HARD_CAP", "PREFERENCE", "UNKNOWN"] = "UNKNOWN"
    window = before + text[end: min(len(text), end + 8)]
    if re.search(r"最多|不超过|别超过|不高于|以内|以下|上限|封顶|控制在|预算", window):
        constraint = "HARD_CAP"
    elif re.search(r"尽量|最好|希望|便宜|左右|大概|大约|差不多|约", window):
        constraint = "PREFERENCE"
    per_person: int | None = None
    total_fen: int | None = None
    if basis == "PER_PERSON":
        per_person = fen
        total_fen = fen * passenger_count if passenger_count else None
    elif basis == "TOTAL":
        total_fen = fen
        if passenger_count and fen % passenger_count == 0:
            per_person = fen // passenger_count
    value = BudgetValue(
        spoken_amount_fen=fen,
        basis=basis,
        scope=scope,
        constraint=constraint,
        per_person_fen=per_person,
        total_fen=total_fen,
    )
    return BudgetMatch(raw=text[start:end], start=start, end=end, value=value)
