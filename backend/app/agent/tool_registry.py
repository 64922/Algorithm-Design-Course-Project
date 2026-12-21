"""工具白名单注册表与服务端绑定的执行上下文。

共 22 个工具。模型无直接提交交易权限：白名单中不存在任何提交交易工具；
未交付能力在注册表中明确标记为不可用，绝不伪造成功。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.agent import tool_schemas
from app.agent.errors import ErrorInfo, error_for
from app.agent.railway_source_stage import (
    bind_railway_handler,
    plan_online_error_callback,
)
from app.agent.tool_schemas import (
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTrainDetailsInput,
    GetTrainDetailsOutput,
    PlanTripData,
    PlanTripInput,
    PlanTripOutput,
    ResolveStationInput,
    ResolveStationOutput,
    SearchTrainsInput,
    SearchTrainsOutput,
)
from app.core.config import Settings
from app.core.time import utc_now
from app.rag.qa_contracts import KnowledgeQueryResolution
from app.rag.tool_schemas import (  # noqa: F401  # 复用 #19 知识工具契约
    GetKnowledgeSourceInput,
    GetKnowledgeSourceOutput,
    SearchRailwayKnowledgeInput,
    SearchRailwayKnowledgeOutput,
)
from app.rag.tools import KnowledgeToolService
from app.railway.enums import DataSource
from app.railway.online_client import JisuOnlineClient
from app.railway.service import RailwayQueryService
from app.tool_contract import ToolError, ToolStatus
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError
from app.trips.schemas import TripPlan


class ToolMode(StrEnum):
    READ = "READ"
    WRITE = "WRITE"


@dataclass(frozen=True)
class ConfirmationBinding:
    """由服务端绑定的当前待确认操作上下文，模型不可自行传入。"""

    pending_operation_id: uuid.UUID | None = None
    operation_type: str | None = None
    expected_revision: int | None = None
    confirmed: bool = False


@dataclass(frozen=True)
class AgentContext:
    """服务端绑定的会话、执行、来源授权与确认上下文。"""

    run_id: uuid.UUID
    conversation_id: uuid.UUID
    state_revision: int = 1
    source_authorization: str = "READ_ONLY_LOCAL"
    confirmation: ConfirmationBinding | None = None
    allowed_trip_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    allowed_order_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    allowed_ticket_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    allowed_candidate_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    allowed_option_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    allowed_passenger_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    trip_revisions: dict[uuid.UUID, int] = field(default_factory=dict)
    allow_write_tools: bool = True
    knowledge_resolution: KnowledgeQueryResolution | None = None
    railway_source: str = "LOCAL_SIMULATED"
    cancel_check: Callable[[], bool] | None = None
    railway_failures: list[dict[str, Any]] = field(default_factory=list)


ToolHandler = Callable[[Any, AgentContext], BaseModel]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    display_text: str
    mode: ToolMode
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    available: bool
    unavailable_reason: str | None = None
    handler: ToolHandler | None = None


@dataclass(frozen=True)
class ToolAvailability:
    name: str
    available: bool
    reason: str | None
    mode: ToolMode


@dataclass(frozen=True)
class _ToolCatalogEntry:
    name: str
    display_text: str
    mode: ToolMode
    input_model: type[BaseModel]
    output_model: type[BaseModel]


def _entry(
    name: str,
    display_text: str,
    input_model: type[BaseModel],
    output_model: type[BaseModel],
    *,
    mode: ToolMode = ToolMode.READ,
) -> _ToolCatalogEntry:
    return _ToolCatalogEntry(name, display_text, mode, input_model, output_model)


_TOOL_CATALOG: tuple[_ToolCatalogEntry, ...] = (
    _entry("resolve_station", "解析车站", ResolveStationInput, ResolveStationOutput),
    _entry("search_trains", "查询车次", SearchTrainsInput, SearchTrainsOutput),
    _entry("get_train_details", "查询车次详情", GetTrainDetailsInput, GetTrainDetailsOutput),
    _entry("check_availability", "刷新余票", CheckAvailabilityInput, CheckAvailabilityOutput),
    _entry("plan_trip", "规划行程", PlanTripInput, PlanTripOutput),
    _entry(
        "modify_trip",
        "修改行程草案",
        tool_schemas.ModifyTripInput,
        tool_schemas.ModifyTripOutput,
    ),
    _entry(
        "compare_trips",
        "比较方案",
        tool_schemas.CompareTripsInput,
        tool_schemas.CompareTripsOutput,
    ),
    _entry(
        "recommend_trips",
        "推荐方案",
        tool_schemas.RecommendTripsInput,
        tool_schemas.RecommendTripsOutput,
    ),
    _entry(
        "list_trips",
        "查询已保存计划",
        tool_schemas.ListTripsInput,
        tool_schemas.ListTripsOutput,
    ),
    _entry("get_trip", "读取行程计划", tool_schemas.GetTripInput, tool_schemas.GetTripOutput),
    _entry(
        "save_trip",
        "保存计划",
        tool_schemas.SaveTripInput,
        tool_schemas.SaveTripOutput,
        mode=ToolMode.WRITE,
    ),
    _entry(
        "rename_trip",
        "重命名计划",
        tool_schemas.RenameTripInput,
        tool_schemas.RenameTripOutput,
        mode=ToolMode.WRITE,
    ),
    _entry(
        "copy_trip",
        "复制计划",
        tool_schemas.CopyTripInput,
        tool_schemas.CopyTripOutput,
        mode=ToolMode.WRITE,
    ),
    _entry(
        "delete_trip",
        "删除计划",
        tool_schemas.DeleteTripInput,
        tool_schemas.DeleteTripOutput,
        mode=ToolMode.WRITE,
    ),
    _entry(
        "list_orders",
        "查询订单列表",
        tool_schemas.ListOrdersInput,
        tool_schemas.ListOrdersOutput,
    ),
    _entry(
        "get_order_details",
        "查询订单详情",
        tool_schemas.GetOrderDetailsInput,
        tool_schemas.GetOrderDetailsOutput,
    ),
    _entry(
        "estimate_fee", "试算费用", tool_schemas.EstimateFeeInput, tool_schemas.EstimateFeeOutput
    ),
    _entry(
        "prepare_booking",
        "准备购票报价",
        tool_schemas.PrepareBookingInput,
        tool_schemas.PrepareBookingOutput,
    ),
    _entry(
        "prepare_refund",
        "准备退票报价",
        tool_schemas.PrepareRefundInput,
        tool_schemas.PrepareRefundOutput,
    ),
    _entry(
        "prepare_change",
        "准备改签报价",
        tool_schemas.PrepareChangeInput,
        tool_schemas.PrepareChangeOutput,
    ),
    _entry(
        "search_railway_knowledge",
        "检索铁路知识",
        SearchRailwayKnowledgeInput,
        SearchRailwayKnowledgeOutput,
    ),
    _entry(
        "get_knowledge_source",
        "读取知识来源",
        GetKnowledgeSourceInput,
        GetKnowledgeSourceOutput,
    ),
)
_TOOL_BY_NAME: dict[str, _ToolCatalogEntry] = {item.name: item for item in _TOOL_CATALOG}
ALL_TOOL_NAMES: tuple[str, ...] = tuple(item.name for item in _TOOL_CATALOG)
_UNAVAILABLE_REASON = "该工具能力尚未交付或当前不可用（TOOL_NOT_AVAILABLE）"


def _error_output(
    output_model: type[BaseModel],
    status: ToolStatus,
    code: str,
    message: str,
    retryable: bool,
) -> BaseModel:
    return output_model.model_validate(
        {
            "status": status,
            "data": None,
            "error": ToolError(code=code, message=message, retryable=retryable),
            "missing_fields": [],
            "degraded": False,
        }
    )


def _railway_handler(method: Callable[[Any], BaseModel]) -> ToolHandler:
    def handle(payload: Any, _context: AgentContext) -> BaseModel:
        return method(payload)

    return handle


class ToolRegistry:
    def __init__(self, *, online_railway_configured: bool = False) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self.online_railway_configured = online_railway_configured

    @classmethod
    def create_default(
        cls,
        database: Any,
        *,
        clock: Callable[[], Any] = utc_now,
        settings: Settings | None = None,
        knowledge_service: KnowledgeToolService | None = None,
        online_client: JisuOnlineClient | None = None,
    ) -> ToolRegistry:
        resolved_settings = settings or Settings()
        railway = RailwayQueryService(
            database,
            clock=clock,
            online_client=online_client,
            settings=resolved_settings,
        )
        registry = cls(online_railway_configured=railway.online_configured)
        planning = _build_planning_service(database, clock=clock, railway=railway)
        knowledge = knowledge_service or KnowledgeToolService.from_settings(
            database, resolved_settings, clock=clock
        )

        def plan_trip_handler(payload: Any, context: AgentContext) -> BaseModel:
            request = PlanTripInput.model_validate(payload)
            result = planning.plan_trip(
                request.plan,
                source=DataSource(context.railway_source),
                cancel_check=context.cancel_check,
                on_online_error=plan_online_error_callback(context),
            )
            result_set_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"railmind:planning:{request.plan.id}:{request.plan.revision}",
            )
            return PlanTripOutput(
                status=ToolStatus.SUCCESS,
                data=PlanTripData(result_set_id=result_set_id, planning_result=result),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        def get_trip_handler(payload: Any, _context: AgentContext) -> BaseModel:
            request = tool_schemas.GetTripInput.model_validate(payload)
            try:
                with database.session() as session:
                    plan: TripPlan = trips_service.get_trip(session, request.trip_id)
            except TripNotFound:
                return tool_schemas.GetTripOutput(
                    status=ToolStatus.NO_RESULT,
                    data=None,
                    error=None,
                    missing_fields=[],
                    degraded=False,
                )
            except TripValidationError:
                return _error_output(
                    tool_schemas.GetTripOutput,
                    ToolStatus.FAILED,
                    "TRIP_INVALID",
                    "行程计划数据无效，无法读取",
                    False,
                )
            except SQLAlchemyError:
                return _error_output(
                    tool_schemas.GetTripOutput,
                    ToolStatus.UNAVAILABLE,
                    "DATA_SOURCE_UNAVAILABLE",
                    "本地行程数据暂不可用，请稍后重试",
                    True,
                )
            return tool_schemas.GetTripOutput(
                status=ToolStatus.SUCCESS,
                data=plan,
                error=None,
                missing_fields=[],
                degraded=False,
            )

        handlers: dict[str, ToolHandler] = {
            "resolve_station": _railway_handler(railway.resolve_station),
            "search_trains": bind_railway_handler(railway, "search_trains"),
            "get_train_details": bind_railway_handler(railway, "get_train_details"),
            "check_availability": bind_railway_handler(railway, "check_availability"),
            "plan_trip": plan_trip_handler,
            "get_trip": get_trip_handler,
            "search_railway_knowledge": _railway_handler(knowledge.search_railway_knowledge),
            "get_knowledge_source": _railway_handler(knowledge.get_knowledge_source),
        }
        for item in _TOOL_CATALOG:
            handler = handlers.get(item.name)
            registry.register(
                ToolSpec(
                    name=item.name,
                    display_text=item.display_text,
                    mode=item.mode,
                    input_model=item.input_model,
                    output_model=item.output_model,
                    available=handler is not None,
                    unavailable_reason=None if handler is not None else _UNAVAILABLE_REASON,
                    handler=handler,
                )
            )
        return registry

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def override(
        self,
        name: str,
        *,
        handler: ToolHandler | None = None,
        mode: ToolMode | None = None,
        available: bool | None = None,
        display_text: str | None = None,
    ) -> ToolSpec:
        current = self._specs.get(name)
        if current is None:
            raise KeyError(name)
        updated = ToolSpec(
            name=current.name,
            display_text=display_text or current.display_text,
            mode=mode or current.mode,
            input_model=current.input_model,
            output_model=current.output_model,
            available=current.available if available is None else available,
            unavailable_reason=(
                None
                if (available if available is not None else current.available)
                else current.unavailable_reason or _UNAVAILABLE_REASON
            ),
            handler=handler if handler is not None else current.handler,
        )
        self._specs[name] = updated
        return updated

    def spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self) -> tuple[str, ...]:
        ordered = [name for name in ALL_TOOL_NAMES if name in self._specs]
        extras = sorted(set(self._specs) - set(ALL_TOOL_NAMES))
        return tuple(ordered + extras)

    def is_available(self, name: str) -> bool:
        spec = self._specs.get(name)
        return spec is not None and spec.available

    def availability_report(self) -> tuple[ToolAvailability, ...]:
        return tuple(
            ToolAvailability(
                name=name,
                available=spec.available,
                reason=spec.unavailable_reason,
                mode=spec.mode,
            )
            for name in self.names()
            for spec in [self._specs[name]]
        )


def create_tool_registry(
    database: Any,
    *,
    clock: Callable[[], Any] = utc_now,
    settings: Settings | None = None,
    knowledge_service: KnowledgeToolService | None = None,
    online_client: JisuOnlineClient | None = None,
) -> ToolRegistry:
    return ToolRegistry.create_default(
        database,
        clock=clock,
        settings=settings,
        knowledge_service=knowledge_service,
        online_client=online_client,
    )


def _build_planning_service(
    database: Any,
    *,
    clock: Callable[[], Any],
    railway: RailwayQueryService | None = None,
) -> Any:
    from app.planning.service import PlanningService

    return PlanningService(database, clock=clock, railway=railway)


def error_for_graph(code: str) -> ErrorInfo:
    return error_for(code)


__all__ = [
    "ALL_TOOL_NAMES",
    "AgentContext",
    "ConfirmationBinding",
    "ToolAvailability",
    "ToolHandler",
    "ToolMode",
    "ToolRegistry",
    "ToolSpec",
    "create_tool_registry",
    "error_for_graph",
]
