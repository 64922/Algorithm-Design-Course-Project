"""退票费结构化规则：仅绑定已核验的 12306 官方知识版本与片段内容。

规则来源为仓库固定资料 `data/knowledge/documents/window-refund.json` 问答 5
（《售票窗口退票》，版本 2026-12-20，verified_at=2026-12-20）。运行时必须同时
命中数据库中的启用、已核验文档且片段内容 SHA-256 一致，否则视为规则不可用，
不输出确定金额，不使用原型 5% 演示费率。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc
from app.rag.models import KnowledgeChunk, KnowledgeDocument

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


def _rule_unavailable(message: str, code: str = "REFUND_RULE_UNAVAILABLE") -> RefundRuleResolution:
    return RefundRuleResolution(rule=None, reason_code=code, message=message)


def load_verified_refund_rule(
    session: Session, now: datetime
) -> RefundRuleResolution:
    """核对数据库中的官方文档版本、启用/核验状态与片段内容哈希。"""

    local_date: date = to_utc(now).astimezone(SHANGHAI_TZ).date()
    document = session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.source_url == RULE_DOCUMENT_SOURCE_URL,
            KnowledgeDocument.version == RULE_DOCUMENT_VERSION,
        )
    )
    if document is None:
        return _rule_unavailable(
            "退票费率规则版本未导入或未核验（未找到已核验的《售票窗口退票》版本），"
            "无法给出确定金额"
        )
    if not document.enabled or document.unavailable_reason:
        return _rule_unavailable("退票费率规则版本当前不可用或未启用，无法给出确定金额")
    if document.verified_at is None or document.verified_at > local_date:
        return _rule_unavailable("退票费率规则版本尚未完成核验，无法给出确定金额")
    if document.effective_at is not None and document.effective_at > local_date:
        return _rule_unavailable("退票费率规则版本尚未生效，无法给出确定金额")
    if document.expires_at is not None and document.expires_at < local_date:
        return _rule_unavailable("退票费率规则版本已失效，无法给出确定金额")
    if document.title != RULE_DOCUMENT_TITLE:
        return _rule_unavailable("退票费率规则来源标题与已核验版本不一致，无法给出确定金额")
    chunk = session.scalar(
        select(KnowledgeChunk).where(
            KnowledgeChunk.document_id == document.id,
            KnowledgeChunk.position == RULE_CHUNK_POSITION,
        )
    )
    if chunk is None:
        return _rule_unavailable("退票费率规则原文片段缺失，无法给出确定金额")
    if not chunk.section.startswith(RULE_CHUNK_SECTION_PREFIX):
        return _rule_unavailable("退票费率规则原文定位与已核验版本不一致，无法给出确定金额")
    digest = hashlib.sha256(chunk.content.encode("utf-8")).hexdigest()
    if digest != RULE_CHUNK_SHA256:
        return _rule_unavailable("退票费率规则原文内容与已核验版本不一致，无法给出确定金额")
    return RefundRuleResolution(rule=RULE)


def _round_to_rule_unit(raw_fen: Fraction, rule: RefundFeeRule) -> int:
    unit = rule.rounding_unit_fen
    whole_units = int(raw_fen // unit)
    tail = raw_fen - whole_units * unit
    if tail < rule.rounding_drop_below_fen:
        return whole_units * unit
    if tail < rule.rounding_round_up_at_fen:
        return whole_units * unit + unit
    return (whole_units + 1) * unit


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
    raw_fee = Fraction(price_fen * tier.rate_basis_points, 10000)
    rounded = _round_to_rule_unit(raw_fee, rule)
    fee_fen = max(rounded, rule.min_fee_fen)
    fee_fen = min(fee_fen, price_fen)
    return RefundFeeAssessment(
        eligible=True,
        fee_fen=fee_fen,
        refund_amount_fen=price_fen - fee_fen,
        rule_version=rule.version,
        tier_key=tier.tier_key,
    )


def tier_window_label(tier_key: str | None) -> str:
    return {
        "FREE": "开车前8天（含）以上免收退票费",
        "GE_48H": "开车前48小时以上按票价5%计",
        "GE_24H": "开车前24小时以上、不足48小时按票价10%计",
        "LT_24H": "开车前不足24小时按票价20%计",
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
    "RefundFeeAssessment",
    "RefundFeeRule",
    "RefundFeeTier",
    "RefundRuleResolution",
    "assess_refund_fee",
    "load_verified_refund_rule",
    "tier_window_label",
]
