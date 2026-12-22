"""退票费结构化规则：仅绑定已核验的 12306 官方知识版本与片段内容。

规则来源为仓库固定资料 `data/knowledge/documents/window-refund.json` 问答 5
（《售票窗口退票》，版本 2026-12-20，verified_at=2026-12-20）。运行时必须同时
命中数据库中的启用、已核验文档且片段内容 SHA-256 一致，否则视为规则不可用，
不输出确定金额，不使用原型 5% 演示费率。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.ticketing.fee_rounding import round_fee_to_rule_unit
from app.ticketing.rule_document import (
    VerifiedRuleDocumentSpec,
    verify_verified_rule_document,
)

RULE_DOCUMENT_SOURCE_URL = "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"
RULE_DOCUMENT_TITLE = "售票窗口退票"
RULE_DOCUMENT_VERSION = "2026-12-20"
RULE_PUBLISHER = "中国铁路12306网站"
RULE_CHUNK_POSITION = 5
RULE_CHUNK_LOCATION = "问答 5（原文段落 1-3）"
RULE_CHUNK_SECTION_PREFIX = "常见问题 > 售票窗口退票 > 问答 5：退票费怎么收？"
RULE_CHUNK_SHA256 = "496fbe6233b91e56993ad91dd03458b0c7b7d9ad85470c54e09b3cbb4f4c875c"
RULE_VERSION = "12306-window-refund@2026-12-20#qa-5"
RULE_SOURCE_LABEL = (
    f"{RULE_DOCUMENT_TITLE}（{RULE_PUBLISHER}，版本 {RULE_DOCUMENT_VERSION}，"
    f"{RULE_CHUNK_LOCATION}）"
)
_RULE_DOCUMENT_SPEC = VerifiedRuleDocumentSpec(
    topic="退票",
    source_url=RULE_DOCUMENT_SOURCE_URL,
    title=RULE_DOCUMENT_TITLE,
    version=RULE_DOCUMENT_VERSION,
    chunk_position=RULE_CHUNK_POSITION,
    section_prefix=RULE_CHUNK_SECTION_PREFIX,
    chunk_sha256=RULE_CHUNK_SHA256,
)


@dataclass(frozen=True)
class RefundFeeTier:
    min_seconds_before_departure: int
    rate_basis_points: int
    tier_key: str


@dataclass(frozen=True)
class RefundFeeRule:
    version: str
    source_label: str
    tiers: tuple[RefundFeeTier, ...]
    rounding_unit_fen: int = 50
    rounding_drop_below_fen: int = 25
    rounding_round_up_at_fen: int = 75
    min_fee_fen: int = 200


_DAY_SECONDS = 24 * 3600
_HOUR_SECONDS = 3600
RULE = RefundFeeRule(
    version=RULE_VERSION,
    source_label=RULE_SOURCE_LABEL,
    tiers=(
        RefundFeeTier(8 * _DAY_SECONDS, 0, "FREE"),
        RefundFeeTier(48 * _HOUR_SECONDS, 500, "GE_48H"),
        RefundFeeTier(24 * _HOUR_SECONDS, 1000, "GE_24H"),
        RefundFeeTier(0, 2000, "LT_24H"),
    ),
)


@dataclass(frozen=True)
class RefundRuleResolution:
    rule: RefundFeeRule | None
    reason_code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class RefundFeeAssessment:
    eligible: bool
    fee_fen: int | None
    refund_amount_fen: int | None
    rule_version: str | None
    tier_key: str | None
    reason_code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class DifferenceRefundFeeAssessment:
    fee_fen: int
    tier_key: str
    rule_version: str


def _rule_unavailable(message: str, code: str = "REFUND_RULE_UNAVAILABLE") -> RefundRuleResolution:
    return RefundRuleResolution(rule=None, reason_code=code, message=message)


def load_verified_refund_rule(
    session: Session, now: datetime
) -> RefundRuleResolution:
    """核对数据库中的官方文档版本、启用/核验状态与片段内容哈希。"""

    check = verify_verified_rule_document(session, now, _RULE_DOCUMENT_SPEC)
    if not check.ok:
        return _rule_unavailable(check.message or "退票费率规则不可用，无法给出确定金额")
    return RefundRuleResolution(rule=RULE)


def _rounded_charged_fee(base_fen: int, rate_basis_points: int, rule: RefundFeeRule) -> int:
    raw_fee = Fraction(base_fen * rate_basis_points, 10000)
    rounded = round_fee_to_rule_unit(
        raw_fee,
        unit_fen=rule.rounding_unit_fen,
        drop_below_fen=rule.rounding_drop_below_fen,
        round_up_at_fen=rule.rounding_round_up_at_fen,
    )
    fee_fen = max(rounded, rule.min_fee_fen)
    return min(fee_fen, base_fen)


def assess_refund_fee(
    *,
    price_fen: int,
    departure_at: datetime,
    now: datetime,
    rule: RefundFeeRule,
    replaced: bool = False,
) -> RefundFeeAssessment:
    """按已核验结构化规则试算单票退票费；条件不完整时不返回确定金额。"""

    if price_fen < 0:
        raise ValueError("票面金额不能为负")
    if replaced:
        return RefundFeeAssessment(
            eligible=False,
            fee_fen=None,
            refund_amount_fen=None,
            rule_version=rule.version,
            tier_key=None,
            reason_code="CONDITIONS_INCOMPLETE",
            message=(
                "改签后车票的退票费需结合原票开车时间与改签时间核实，当前条件不完整，"
                "不报确定金额"
            ),
        )
    now_utc = to_utc(now)
    departure_utc = to_utc(departure_at)
    if now_utc >= departure_utc:
        return RefundFeeAssessment(
            eligible=False,
            fee_fen=None,
            refund_amount_fen=None,
            rule_version=rule.version,
            tier_key=None,
            reason_code="AFTER_DEPARTURE",
            message="车票发站开车后不办理退票（异常运输情形需按铁路规定另行核实），不报确定金额",
        )
    seconds = int((departure_utc - now_utc).total_seconds())
    if seconds < 0:
        seconds = 0
    tier = next(
        item for item in rule.tiers if seconds >= item.min_seconds_before_departure
    )
    if tier.rate_basis_points == 0:
        return RefundFeeAssessment(
            eligible=True,
            fee_fen=0,
            refund_amount_fen=price_fen,
            rule_version=rule.version,
            tier_key=tier.tier_key,
        )
    fee_fen = _rounded_charged_fee(price_fen, tier.rate_basis_points, rule)
    return RefundFeeAssessment(
        eligible=True,
        fee_fen=fee_fen,
        refund_amount_fen=price_fen - fee_fen,
        rule_version=rule.version,
        tier_key=tier.tier_key,
    )


def assess_difference_refund_fee(
    *,
    difference_fen: int,
    original_departure_at: datetime,
    now: datetime,
    rule: RefundFeeRule,
) -> DifferenceRefundFeeAssessment:
    """改签新票低于原票时，对差额按退票规则核收的退票费。

    原票已过发站开车时刻时，按退票规则问答 5“开车后办理车票改签产生票价差额需退还时，
    按开车前不足 24 小时标准”计 20%；否则按原票距开车时间的退票费档位计算。
    """

    if difference_fen < 0:
        raise ValueError("差额基数不能为负")
    if difference_fen == 0:
        return DifferenceRefundFeeAssessment(0, "NO_DIFFERENCE", rule.version)
    now_utc = to_utc(now)
    departure_utc = to_utc(original_departure_at)
    if now_utc >= departure_utc:
        tier_key, rate_basis_points = "AFTER_DEPARTURE_LT_24H", 2000
    else:
        seconds = int((departure_utc - now_utc).total_seconds())
        tier = next(
            item for item in rule.tiers if seconds >= item.min_seconds_before_departure
        )
        tier_key, rate_basis_points = tier.tier_key, tier.rate_basis_points
    if rate_basis_points == 0:
        return DifferenceRefundFeeAssessment(0, tier_key, rule.version)
    fee_fen = _rounded_charged_fee(difference_fen, rate_basis_points, rule)
    return DifferenceRefundFeeAssessment(fee_fen, tier_key, rule.version)


def tier_window_label(tier_key: str | None) -> str:
    return {
        "FREE": "开车前8天（含）以上免收退票费",
        "GE_48H": "开车前48小时以上按票价5%计",
        "GE_24H": "开车前24小时以上、不足48小时按票价10%计",
        "LT_24H": "开车前不足24小时按票价20%计",
        "AFTER_DEPARTURE_LT_24H": "开车后办理改签产生差额退还按不足24小时20%计",
    }.get(tier_key or "", "退票费按已核验规则核实")


__all__ = [
    "RULE",
    "RULE_CHUNK_LOCATION",
    "RULE_CHUNK_SHA256",
    "RULE_DOCUMENT_SOURCE_URL",
    "RULE_DOCUMENT_TITLE",
    "RULE_DOCUMENT_VERSION",
    "RULE_SOURCE_LABEL",
    "RULE_VERSION",
    "DifferenceRefundFeeAssessment",
    "RefundFeeAssessment",
    "RefundFeeRule",
    "RefundFeeTier",
    "RefundRuleResolution",
    "assess_difference_refund_fee",
    "assess_refund_fee",
    "load_verified_refund_rule",
    "tier_window_label",
]
