"""知识文档时效可用性与代表版本选择（REST 阅读与检索共用同一规则）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from app.core.time import SHANGHAI_TZ, to_utc, utc_now


class AvailabilityFields(Protocol):
    @property
    def enabled(self) -> bool: ...

    @property
    def verified_at(self) -> date | None: ...

    @property
    def effective_at(self) -> date | None: ...

    @property
    def expires_at(self) -> date | None: ...

    @property
    def unavailable_reason(self) -> str | None: ...


def today_in_shanghai(now: datetime | None = None) -> date:
    current = to_utc(now) if now is not None else utc_now()
    return current.astimezone(SHANGHAI_TZ).date()


def availability(document: AvailabilityFields, today: date) -> tuple[bool, str | None]:
    if not document.enabled:
        return False, document.unavailable_reason or "该文档未启用"
    if document.verified_at is None:
        return False, document.unavailable_reason or "该文档尚未完成人工核验"
    if document.effective_at is not None and today < document.effective_at:
        return False, f"尚未生效（生效日期 {document.effective_at.isoformat()}）"
    if document.expires_at is not None and today > document.expires_at:
        return False, f"已失效（失效日期 {document.expires_at.isoformat()}）"
    return True, None


def can_expose_chunks(document: AvailabilityFields) -> bool:
    # 未核验或未启用的文档绝不返回正文；已核验启用但超出日期范围的版本可回读原文。
    return document.enabled and document.verified_at is not None
