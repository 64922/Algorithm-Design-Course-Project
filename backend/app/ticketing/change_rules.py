"""改签费结构化规则：绑定已核验的 12306《改签》版本与问答 9 原文片段。

规则来源为仓库固定资料 `data/knowledge/documents/window-endorse.json` 问答 9
（《改签》，版本 2026-12-20，verified_at=2026-12-20）。运行时必须命中数据库中的
启用、已核验文档且片段内容 SHA-256 一致，否则不报确定金额。

当新票票价低于原票时，差额部分另按已核验退票规则（问答 5/问答 6）核收退票费：
原票已开车按 20%，未开车按距开车时间退票费档位（≥8 天免费、≥48h 5%、
≥24h 不足 48h 10%、不足 24h 20%），收费档最低 2 元且封顶不超过差额基数，
尾数使用与退票规则相同的 5 角取整。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc
from app.ticketing.fee_rounding import round_fee_to_rule_unit
from app.ticketing.refund_rules import (
    RefundFeeRule,
    assess_difference_refund_fee,
)
from app.ticketing.rule_document import (
    VerifiedRuleDocumentSpec,
    verify_verified_rule_document,
)

RULE_DOCUMENT_SOURCE_URL = "https://kyfw.12306.cn/otn/gonggao/windowEndorse.html"
RULE_DOCUMENT_TITLE = "改签"
RULE_DOCUMENT_VERSION = "2026-12-20"
RULE_PUBLISHER = "中国铁路12306网站"
RULE_CHUNK_POSITION = 9
RULE_CHUNK_LOCATION = "问答 9（原文段落 1-7）"
RULE_CHUNK_SECTION_PREFIX = "常见问题 > 改签 > 问答 9：改签费怎么收？"
RULE_CHUNK_SHA256 = "0a87c9a8e9cf4b2748dc96a12574aed41b5587301894036aa3f3d94b84bf7519"
RULE_VERSION = "12306-window-endorse@2026-12-20#qa-9"
RULE_SOURCE_LABEL = (
    f"{RULE_DOCUMENT_TITLE}（{RULE_PUBLISHER}，版本 {RULE_DOCUMENT_VERSION}，"
    f"{RULE_CHUNK_LOCATION}）"
)
_RULE_DOCUMENT_SPEC = VerifiedRuleDocumentSpec(
    topic="改签",
    source_url=RULE_DOCUMENT_SOURCE_URL,
    title=RULE_DOCUMENT_TITLE,
    version=RULE_DOCUMENT_VERSION,
    chunk_position=RULE_CHUNK_POSITION,
    section_prefix=RULE_CHUNK_SECTION_PREFIX,
    chunk_sha256=RULE_CHUNK_SHA256,
)

_HOUR_SECONDS = 3600


@dataclass(frozen=True)
class ChangeFeeRule:
    version: str
    source_label: str
    rounding_unit_fen: int = 50
    rounding_drop_below_fen: int = 25
    rounding_round_up_at_fen: int = 75


RULE = ChangeFeeRule(version=RULE_VERSION, source_label=RULE_SOURCE_LABEL)


@dataclass(frozen=True)
class ChangeRuleResolution:
    rule: ChangeFeeRule | None
    reason_code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class ChangeFeeAssessment:
    eligible: bool
    fee_fen: int | None
    price_difference_fen: int | None
    settlement_fen: int | None
    rule_version: str | None
    tier_key: str | None
    change_fee_fen: int | None = None
    difference_refund_fee_fen: int | None = None
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None
    reason_code: str | None = None
    message: str | None = None


def _rule_unavailable(message: str) -> ChangeRuleResolution:
    return ChangeRuleResolution(
        rule=None, reason_code="CHANGE_RULE_UNAVAILABLE", message=message
    )


def load_verified_change_rule(session: Session, now: datetime) -> ChangeRuleResolution:
    """核对数据库中文档版本、启用/核验状态与问答 9 片段内容哈希。"""

    check = verify_verified_rule_document(session, now, _RULE_DOCUMENT_SPEC)
    if not check.ok:
        return _rule_unavailable(check.message or "改签费率规则不可用，无法给出确定金额")
    return ChangeRuleResolution(rule=RULE)


def _local_date(value: datetime) -> date:
    return to_utc(value).astimezone(SHANGHAI_TZ).date()


def _ineligible(
    *,
    rule: ChangeFeeRule,
    reason_code: str,
    message: str,
) -> ChangeFeeAssessment:
    return ChangeFeeAssessment(
        eligible=False,
        fee_fen=None,
        price_difference_fen=None,
        settlement_fen=None,
        rule_version=rule.version,
        tier_key=None,
        reason_code=reason_code,
        message=message,
    )


def assess_change_fee(
    *,
    original_price_fen: int,
    new_price_fen: int,
    original_departure_at: datetime,
    new_departure_at: datetime,
    now: datetime,
    rule: ChangeFeeRule,
    refund_rule: RefundFeeRule | None = None,
) -> ChangeFeeAssessment:
    """按问答 9 梯次、问答 5/6 差额退票费与尾数取整规则试算单票改签费用。"""

    if original_price_fen < 0 or new_price_fen < 0:
        raise ValueError("票面金额不能为负")
    now_utc = to_utc(now)
    old_dep = to_utc(original_departure_at)
    new_dep = to_utc(new_departure_at)
    if new_dep <= now_utc:
        return _ineligible(
            rule=rule,
            reason_code="REPLACEMENT_DEPARTED",
            message="替代车次已开车，不能改签至该车次，不报确定金额",
        )
    old_date = _local_date(old_dep)
    new_date = _local_date(new_dep)
    if now_utc >= old_dep:
        if _local_date(now_utc) != old_date:
            return _ineligible(
                rule=rule,
                reason_code="AFTER_DEPARTURE_DAY_END",
                message="原票已过乘车日期当日，无法在系统内改签，不报确定金额",
            )
        if new_date == old_date:
            rate_bps, tier_key = 0, "AFTER_DEPARTURE_SAME_DAY"
        elif new_date > old_date:
            rate_bps, tier_key = 4000, "AFTER_DEPARTURE_NEXT_DAY"
        else:
            return _ineligible(
                rule=rule,
                reason_code="REPLACEMENT_TIME_INVALID",
                message="替代车次乘车日期早于原票乘车日期，不报确定金额",
            )
    else:
        seconds = int((old_dep - now_utc).total_seconds())
        if seconds >= 48 * _HOUR_SECONDS:
            rate_bps, tier_key = 0, "GE_48H"
        elif new_date <= old_date:
            rate_bps, tier_key = 0, "LT_48H_SAME_OR_EARLIER_DATE"
        elif seconds >= 24 * _HOUR_SECONDS:
            rate_bps, tier_key = 500, "GE_24H_LT_48H_NEXT_DATE"
        else:
            rate_bps, tier_key = 1500, "LT_24H_NEXT_DATE"
    lower_price = min(original_price_fen, new_price_fen)
    if rate_bps == 0 or lower_price == 0:
        change_fee_fen = 0
    else:
        raw_fee = Fraction(lower_price * rate_bps, 10000)
        change_fee_fen = round_fee_to_rule_unit(
            raw_fee,
            unit_fen=rule.rounding_unit_fen,
            drop_below_fen=rule.rounding_drop_below_fen,
            round_up_at_fen=rule.rounding_round_up_at_fen,
        )
    price_difference_fen = new_price_fen - original_price_fen
    difference_refund_fee_fen = 0
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None
    if price_difference_fen < 0:
        if refund_rule is None:
            return _ineligible(
                rule=rule,
                reason_code="REFUND_RULE_UNAVAILABLE",
                message="差额退票费所需的退票规则当前不可用或未核验，无法给出确定金额",
            )
        difference_assessment = assess_difference_refund_fee(
            difference_fen=-price_difference_fen,
            original_departure_at=old_dep,
            now=now_utc,
            rule=refund_rule,
        )
        difference_refund_fee_fen = difference_assessment.fee_fen
        if difference_refund_fee_fen > 0:
            difference_fee_rule_version = refund_rule.version
            difference_fee_rule_source = refund_rule.source_label
    fee_fen = change_fee_fen + difference_refund_fee_fen
    settlement_fen = price_difference_fen + fee_fen
    return ChangeFeeAssessment(
        eligible=True,
        fee_fen=fee_fen,
        price_difference_fen=price_difference_fen,
        settlement_fen=settlement_fen,
        rule_version=rule.version,
        tier_key=tier_key,
        change_fee_fen=change_fee_fen,
        difference_refund_fee_fen=difference_refund_fee_fen,
        difference_fee_rule_version=difference_fee_rule_version,
        difference_fee_rule_source=difference_fee_rule_source,
    )


def settlement_direction(settlement_fen: int) -> str:
    if settlement_fen > 0:
        return "PAY"
    if settlement_fen < 0:
        return "REFUND"
    return "EVEN"


__all__ = [
    "RULE",
    "RULE_CHUNK_LOCATION",
    "RULE_CHUNK_SHA256",
    "RULE_DOCUMENT_SOURCE_URL",
    "RULE_DOCUMENT_TITLE",
    "RULE_DOCUMENT_VERSION",
    "RULE_SOURCE_LABEL",
    "RULE_VERSION",
    "ChangeFeeAssessment",
    "ChangeFeeRule",
    "ChangeRuleResolution",
    "assess_change_fee",
    "load_verified_change_rule",
    "settlement_direction",
]
