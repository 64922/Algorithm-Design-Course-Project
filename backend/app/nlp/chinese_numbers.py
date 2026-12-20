"""中文数词与金额数值解析（不含业务上下文）。"""

from __future__ import annotations

import re
from decimal import Decimal

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000, "亿": 100000000}

def _cn_small_number(text: str) -> int | None:
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        if (head and head not in _CN_DIGITS) or (tail and tail not in _CN_DIGITS):
            return None
        return tens * 10 + ones
    return None


def chinese_to_number(text: str) -> Decimal | None:
    """解析中文/阿拉伯数字金额（元），支持“一千五”“两块五”“1.5万”。"""

    raw = text.strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return Decimal(raw)
    total = Decimal(0)
    section = Decimal(0)
    number: Decimal | None = None
    last_unit = 0
    zero_seen = False
    digits_after_unit = False
    for char in raw:
        if char in _CN_DIGITS:
            digit = Decimal(_CN_DIGITS[char])
            number = digit if number is None else number * 10 + digit
            if char in {"零", "〇"}:
                zero_seen = True
        elif char in ("十", "百", "千"):
            unit = _CN_UNITS[char]
            if number is None:
                number = Decimal(1)
            section += number * unit
            number = None
            last_unit = unit
            digits_after_unit = True
        elif char in ("万", "亿"):
            unit = _CN_UNITS[char]
            if number is not None:
                section += number
                number = None
            if section == 0:
                section = Decimal(1)
            total = (total + section) * unit if unit == 100000000 else total + section * unit
            section = Decimal(0)
            last_unit = unit
            digits_after_unit = True
        else:
            return None
    if number is not None:
        if last_unit >= 100 and not zero_seen and digits_after_unit and raw[-1] in _CN_DIGITS:
            total += section + number * Decimal(last_unit // 10)
        else:
            total += section + number
    else:
        total += section
    return total if total > 0 else None
