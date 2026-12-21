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
from app.railway.schemas import (
    CheckAvailabilityInput,
    GetTrainDetailsInput,
    SearchTrainsInput,
)
from app.railway.service import RailwayQueryService

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler

SourceDecision = Literal["AGREE", "REFUSE", "RETRY"]
FOCUS_SOURCE_KEY = "railway_source"
MODE_ONLINE = "ONLINE"
MODE_SIMULATED = "SIMULATED"

# 拒绝/否定与保留在线：命中后绝不切换模拟。注意不要匹配“不要在线/不要模拟”等同词。
_REFUSE_PATTERNS = (
    re.compile(r"不同意|拒绝|暂不|暂时不|先不|不想|算了|无需切换|不需要切换|不切换|别切换|别切|不换"),
    re.compile(r"不用切换|不用切|不用换|不要切换|不要换|不需要"),
    re.compile(
        r"不用模拟|不要模拟|不使用模拟|不需要模拟|不模拟|别用模拟|别用本地模拟|"
        r"不要用模拟|不要本地模拟|不用本地模拟|不使用本地模拟"
    ),
    re.compile(
        r"(?:继续|保持|保留|仍然|还是|继续使用|保持使用)\s*(?:使用)?在线|"
        r"(?:切换|切回|改用|换成|使用|用)\s*(?:到|回)?\s*在线"
    ),
)
_AGREE_PATTERNS = (
    re.compile(r"模拟"),
    re.compile(r"同意\s*(?:切换|改用|换成|换到|使用本地|用本地)"),
    re.compile(r"^(?:可以|好的|好吧|行)[，,。！!\s]*(?:切换|改用|换成)"),
)
_RETRY_PATTERNS = (
    re.compile(r"重试|再试一次|再查一次|重新查询|重新查|再查一下|重新试|再试|再次查询"),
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
_RECOVERY_MODELS: dict[str, type[BaseModel]] = {
    "search_trains": SearchTrainsInput,
    "get_train_details": GetTrainDetailsInput,
    "check_availability": CheckAvailabilityInput,
}


@dataclass(frozen=True)
class TurnSourcePlan:
    effective_source: DataSource
    focus_record: dict[str, Any] | None = None
    recovery_params: dict[str, Any] | None = None
    recovery_tool: str | None = None
    notice: dict[str, Any] | None = None
    decision: SourceDecision | None = None


def detect_source_decision(text: str) -> SourceDecision | None:
    """仅从用户原话识别切换数据源的明确同意、拒绝或在线阅读重试；否定优先。"""

    normalized = " ".join(text.split())
    if not normalized:
        return None
    if any(pattern.search(normalized) for pattern in _REFUSE_PATTERNS):
        return "REFUSE"
    if any(pattern.search(normalized) for pattern in _AGREE_PATTERNS):
        return "AGREE"
    if any(pattern.search(normalized) for pattern in _RETRY_PATTERNS):
        return "RETRY"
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


def _recovery_params(
    failed_query: object,
) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(failed_query, dict):
        return None
    tool = failed_query.get("tool")
    if not isinstance(tool, str):
        return None
    model = _RECOVERY_MODELS.get(tool)
    if model is None:
        return None
    params = {key: value for key, value in failed_query.items() if key != "tool"}
    try:
        validated = model.model_validate(params)
    except ValidationError:
        return None
    return tool, validated.model_dump(mode="json")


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
            recovery_params=recovery[1] if recovery is not None else None,
            recovery_tool=recovery[0] if recovery is not None else None,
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
    if decision == "RETRY" and existing is not None:
        recovery = _recovery_params(existing.get("failed_query"))
        if recovery is not None:
            tool, params = recovery
            record = _build_record(
                mode=MODE_ONLINE,
                pending_switch=False,
                last_error_code=None,
                last_error_category=None,
                failed_query=None,
                now=now,
            )
            notice = _notice(
                effective_source=SOURCE_ONLINE_JISU,
                pending_switch=False,
                action="ONLINE_RETRY",
                error_code=str(existing.get("last_error_code") or "") or None,
                error_category=str(existing.get("last_error_category") or "") or None,
                message=None,
                guidance=(
                    "用户要求重试在线查询；保持 ONLINE_JISU，按已保存的只读查询重试在线"
                    "（不切换本地模拟数据）。若在线仍失败，保持在线并重新记录待确认，"
                    "不会自动切换模拟。"
                ),
            )
            return TurnSourcePlan(
                effective_source=SOURCE_ONLINE_JISU,
                focus_record=record,
                recovery_params=params,
                recovery_tool=tool,
                notice=notice,
                decision=decision,
            )
        notice = _notice(
            effective_source=SOURCE_ONLINE_JISU,
            pending_switch=True,
            action="ONLINE_RETRY",
            error_code=str(existing.get("last_error_code") or "") or None,
            error_category=str(existing.get("last_error_category") or "") or None,
            message=None,
            guidance=(
                "用户要求重试在线查询；保持 ONLINE_JISU，不切换本地模拟数据。"
                "该故障未保存可自动重跑的查询参数，请提示用户重新发送查询条件。"
            ),
        )
        return TurnSourcePlan(
            effective_source=SOURCE_ONLINE_JISU,
            focus_record=None,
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


def context_source(context: AgentContext) -> DataSource:
    """解析服务端绑定的工具上下文来源；非法值按本地模拟处理。"""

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
                source=context_source(context),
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
    "context_source",
    "detect_source_decision",
    "merge_source_notices",
    "plan_online_error_callback",
    "prepare_turn_source",
    "resolve_effective_source",
]
