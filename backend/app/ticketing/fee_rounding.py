"""票务费用尾数取整：退票费与改签费共用的 5 角单位取整规则。"""

from __future__ import annotations

from fractions import Fraction

RULE_ROUNDING_UNIT_FEN = 50
RULE_ROUNDING_DROP_BELOW_FEN = 25
RULE_ROUNDING_ROUND_UP_AT_FEN = 75


def round_fee_to_rule_unit(
    raw_fen: Fraction,
    *,
    unit_fen: int = RULE_ROUNDING_UNIT_FEN,
    drop_below_fen: int = RULE_ROUNDING_DROP_BELOW_FEN,
    round_up_at_fen: int = RULE_ROUNDING_ROUND_UP_AT_FEN,
) -> int:
    """按 5 角尾数取整：尾数不足 2.5 角舍去，其余进位到下一个 5 角单位。"""

    whole_units = int(raw_fen // unit_fen)
    tail = raw_fen - whole_units * unit_fen
    if tail < drop_below_fen:
        return whole_units * unit_fen
    if tail < round_up_at_fen:
        return whole_units * unit_fen + unit_fen
    return (whole_units + 1) * unit_fen


__all__ = [
    "RULE_ROUNDING_DROP_BELOW_FEN",
    "RULE_ROUNDING_ROUND_UP_AT_FEN",
    "RULE_ROUNDING_UNIT_FEN",
    "round_fee_to_rule_unit",
]
