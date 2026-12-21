"""铁路数据源切换的确定性后端阶段：来源解析、故障待确认、明确同意/拒绝识别。

只有后端根据用户原话与持久化的 pending_switch 状态做决定；模型输出、文档正文
与工具参数都不能授权切换。故障后不自动切换模拟数据，旧结果与旧计划保留。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ValidationError

from app.core.time import to_utc, utc_now
from app.railway.enums import (
    SOURCE_LOCAL_SIMULATED,
    SOURCE_ONLINE_JISU,
    DataSource,
)
from app.railway.online_errors import (
    OnlineFailureCallback,
    OnlineRailwayError,
    sanitize_failure_payload,
)
from app.railway.schemas import SearchTrainsInput
from app.railway.service import RailwayQueryService

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler

SourceDecision = Literal["AGREE", "REFUSE"]
FOCUS_SOURCE_KEY = "railway_source"
MODE_ONLINE = "ONLINE"
MODE_SIMULATED = "SIMULATED"

_REFUSE_PATTERNS = (
    re.compile(r"不同意|拒绝|不要|不用|不要切换|不切换|别切换|别切|无需切换|不需要切换|不用切换|不用切"),
    re.compile(r"不想切换|暂不切换|暂时不切换|先不切换|先不用|算了|不需要"),
    re.compile(r"不用模拟|不要模拟|不使用模拟|不需要模拟|别用模拟|别用本地模拟"),
    re.compile(r"继续在线|保持在线|仍然在线|还是在线|继续使用在线|保持使用在线"),
    re.compile(r"重试|再试一次|再查一次|继续查在线|不用换|不要换|不换"),
)
_AGREE_PATTERNS = (
    re.compile(r"同意|同意切换|同意改用|同意使用"),
    re.compile(r"切换|切到|改用|换成|换成本地|换成模拟"),
    re.compile(r"用模拟|使用模拟|用本地模拟|使用本地模拟|本地模拟数据|模拟数据|模拟查询"),
    re.compile(r"^可以[，,。！!\s]*(用|使用|切换|改用|换成)"),
    re.compile(r"^(好的|好吧|行)[，,。！!\s]*(用|使用|切换|改用|换成)"),
)

_FAILED_QUERY_KEYS = {
    "search_trains": (
        "origin",
        "destination",
        "departure_date",
        "passenger_count",
        "train_types",
        "seat_types",
        "departure_after",
        "arrival_before",
    ),
    "get_train_details": ("candidate_id",),
    "check_availability": ("candidate_id", "seat_type", "passenger_count"),
}
_AUTO_RERUN_TOOL = "search_trains"


@dataclass(frozen=True)
class TurnSourcePlan:
    effective_source: DataSource
    focus_record: dict[str, Any] | None = None
    recovery_params: dict[str, Any] | None = None
    notice: dict[str, Any] | None = None
    decision: SourceDecision | None = None


def detect_source_decision(text: str) -> SourceDecision | None:
    """仅从用户原话识别切换数据源的明确同意或拒绝；否定优先，避免误同意。"""

    normalized = " ".join(text.split())
    if not normalized:
        return None
    if any(pattern.search(normalized) for pattern in _REFUSE_PATTERNS):
        return "REFUSE"
    if any(pattern.search(normalized) for pattern in _AGREE_PATTERNS):
        return "AGREE"
    return None


def _source_record(focus: dict[str, Any]) -> dict[str, Any] | None:
    record = focus.get(FOCUS_SOURCE_KEY)
    return record if isinstance(record, dict) else None


def resolve_effective_source(
    focus: dict[str, Any], *, online_configured: bool
) -> DataSource:
    if not online_configured:
        return SOURCE_LOCAL_SIMULATED
    record = _source_record(focus)
    if record is not None and record.get("mode") == MODE_SIMULATED:
        return SOURCE_LOCAL_SIMULATED
    return SOURCE_ONLINE_JISU


def _updated_at(now: datetime | None) -> str:
    return to_utc(now or utc_now()).isoformat()


def _build_record(
    *,
    mode: str,
    pending_switch: bool,
    last_error_code: object,
    last_error_category: object,
    failed_query: dict[str, Any] | None,
    now: datetime | None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "mode": mode,
        "pending_switch": pending_switch,
        "updated_at": _updated_at(now),
    }
    if isinstance(last_error_code, str) and last_error_code:
        record["last_error_code"] = last_error_code
    if isinstance(last_error_category, str) and last_error_category:
        record["last_error_category"] = last_error_category
    if failed_query:
        record["failed_query"] = failed_query
    return record


def build_failed_query(
    tool: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    allowed = _FAILED_QUERY_KEYS.get(tool)
    if allowed is None:
        return None
    selected = {key: params[key] for key in allowed if key in params}
    clean = sanitize_failure_payload(selected)
    if not clean:
        return None
    return {"tool": tool, **clean}


def _recovery_params(failed_query: object) -> dict[str, Any] | None:
    if not isinstance(failed_query, dict):
        return None
    if failed_query.get("tool") != _AUTO_RERUN_TOOL:
        return None
    params = {key: value for key, value in failed_query.items() if key != "tool"}
    try:
        validated = SearchTrainsInput.model_validate(params)
    except ValidationError:
        return None
    return validated.model_dump(mode="json")


def _notice(
    *,
    effective_source: DataSource,
    pending_switch: bool,
    action: str | None,
    error_code: str | None,
    error_category: str | None,
    message: str | None,
    guidance: str,
) -> dict[str, Any]:
    return {
        "effective_source": effective_source.value,
        "pending_switch": pending_switch,
        "action": action,
        "error_code": error_code,
        "error_category": error_category,
        "message": message,
        "guidance": guidance,
    }


def prepare_turn_source(
    focus: dict[str, Any],
    raw_text: str,
    *,
    online_configured: bool,
    now: datetime | None = None,
) -> TurnSourcePlan:
    if not online_configured:
        return TurnSourcePlan(effective_source=SOURCE_LOCAL_SIMULATED)
    existing = _source_record(focus)
    effective = resolve_effective_source(focus, online_configured=online_configured)
    pending = (
        existing is not None
        and existing.get("pending_switch") is True
        and existing.get("mode") == MODE_ONLINE
    )
    decision = detect_source_decision(raw_text) if pending else None
    if decision == "AGREE" and existing is not None:
        recovery = _recovery_params(existing.get("failed_query"))
        record = _build_record(
            mode=MODE_SIMULATED,
            pending_switch=False,
            last_error_code=existing.get("last_error_code"),
            last_error_category=existing.get("last_error_category"),
            failed_query=None,
            now=now,
        )
        notice = _notice(
            effective_source=SOURCE_LOCAL_SIMULATED,
            pending_switch=False,
            action="SWITCH_AGREED",
            error_code=None,
            error_category=None,
            message=None,
            guidance=(
                "用户已明确同意切换到本地模拟数据；本轮及本会话后续查询使用 "
                "LOCAL_SIMULATED 来源。若保存了之前失败的查询，已用本地模拟只读重跑并"
                "标明来源 LOCAL_SIMULATED；不代表实时余票或开行承诺。"
            ),
        )
        return TurnSourcePlan(
            effective_source=SOURCE_LOCAL_SIMULATED,
            focus_record=record,
            recovery_params=recovery,
            notice=notice,
            decision=decision,
        )
    if decision == "REFUSE" and existing is not None:
        record = _build_record(
            mode=MODE_ONLINE,
            pending_switch=False,
            last_error_code=existing.get("last_error_code"),
            last_error_category=existing.get("last_error_category"),
            failed_query=None,
            now=now,
        )
        notice = _notice(
            effective_source=SOURCE_ONLINE_JISU,
            pending_switch=False,
            action="SWITCH_REFUSED",
            error_code=None,
            error_category=None,
            message=None,
            guidance=(
                "用户拒绝切换到本地模拟数据；保持在线查询（ONLINE_JISU），未运行本地模拟"
                "查询，原有结果与计划保留；可提示用户重试在线查询。"
            ),
        )
        return TurnSourcePlan(
            effective_source=SOURCE_ONLINE_JISU,
            focus_record=record,
            recovery_params=None,
            notice=notice,
            decision=decision,
        )
    return TurnSourcePlan(effective_source=effective)


def build_failure_source_update(
    failures: list[dict[str, Any]], *, now: datetime | None = None
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    relevant = [
        item
        for item in failures
        if item.get("category") not in {"CANCELLED", "NO_DATA"}
    ]
    if not relevant:
        return None
    first = relevant[0]
    code = str(first.get("code") or "RAILWAY_SERVICE_UNAVAILABLE")
    category = str(first.get("category") or "SERVICE_UNAVAILABLE")
    message = str(first.get("message") or "在线铁路查询失败，请稍后重试或切换数据源")
    failed_query = first.get("failed_query")
    clean_query: dict[str, Any] | None = None
    if isinstance(failed_query, dict) and isinstance(failed_query.get("tool"), str):
        clean_query = sanitize_failure_payload(failed_query)
        clean_query["tool"] = failed_query["tool"]
    record = _build_record(
        mode=MODE_ONLINE,
        pending_switch=True,
        last_error_code=code,
        last_error_category=category,
        failed_query=clean_query,
        now=now,
    )
    notice = _notice(
        effective_source=SOURCE_ONLINE_JISU,
        pending_switch=True,
        action="ONLINE_FAILED",
        error_code=code,
        error_category=category,
        message=message,
        guidance=(
            "在线铁路查询失败：请告知用户在线查询失败（不要把故障或无数据表述为无票），"
            "保留原有结果与计划，并询问用户是否重试在线查询或切换到本地模拟数据；"
            "未经用户明确同意不得自动切换到本地模拟数据。"
        ),
    )
    return record, notice


def merge_source_notices(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, Any]:
    if previous is None:
        return current
    merged = dict(current)
    previous_guidance = str(previous.get("guidance") or "")
    if previous_guidance and previous_guidance not in str(current.get("guidance") or ""):
        merged["guidance"] = f"{previous_guidance} {current.get('guidance') or ''}".strip()
    return merged


def _coerce_context_source(context: AgentContext) -> DataSource:
    try:
        return DataSource(context.railway_source)
    except ValueError:
        return SOURCE_LOCAL_SIMULATED


def _online_callback(
    context: AgentContext, tool: str, failed_query: dict[str, Any] | None
) -> OnlineFailureCallback:
    def record(error: OnlineRailwayError) -> None:
        context.railway_failures.append(
            {
                "tool": tool,
                "code": error.code,
                "category": error.category,
                "retryable": error.retryable,
                "message": error.message,
                "failed_query": failed_query,
            }
        )

    return record


def plan_online_error_callback(context: AgentContext) -> OnlineFailureCallback:
    return _online_callback(context, "plan_trip", None)


def bind_railway_handler(
    railway: RailwayQueryService, method_name: str
) -> ToolHandler:
    """把 AgentContext 绑定的有效来源/取消检查/故障观察器接入铁路查询处理器。"""

    def handle(payload: Any, context: AgentContext) -> BaseModel:
        method = getattr(railway, method_name)
        params = (
            payload.model_dump(mode="json")
            if isinstance(payload, BaseModel)
            else {}
        )
        failed_query = build_failed_query(method_name, params)
        return cast(
            BaseModel,
            method(
                payload,
                source=_coerce_context_source(context),
                cancel_check=context.cancel_check,
                on_online_error=_online_callback(context, method_name, failed_query),
            ),
        )

    return handle


__all__ = [
    "FOCUS_SOURCE_KEY",
    "MODE_ONLINE",
    "MODE_SIMULATED",
    "TurnSourcePlan",
    "bind_railway_handler",
    "build_failed_query",
    "build_failure_source_update",
    "detect_source_decision",
    "merge_source_notices",
    "plan_online_error_callback",
    "prepare_turn_source",
    "resolve_effective_source",
]
