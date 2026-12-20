"""工具白名单注册表与服务端绑定的执行上下文。

共 22 个工具。模型无直接提交交易权限：白名单中不存在任何提交交易工具；
未交付能力在注册表中明确标记为不可用，绝不伪造成功。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.agent import tool_schemas
from app.agent.errors import ErrorInfo, error_for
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
from app.rag.tool_schemas import (  # noqa: F401  # 复用 #19 知识工具契约
    GetKnowledgeSourceInput,
    GetKnowledgeSourceOutput,
    SearchRailwayKnowledgeInput,
    SearchRailwayKnowledgeOutput,
)
from app.rag.tools import KnowledgeToolService
from app.railway.enums import ToolStatus
from app.railway.schemas import ToolError
from app.railway.service import RailwayQueryService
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
    trip_revisions: Mapping[uuid.UUID, int] = field(default_factory=dict)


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


ALL_TOOL_NAMES: tuple[str, ...] = (
    "resolve_station",
    "search_trains",
    "get_train_details",
    "check_availability",
    "plan_trip",
    "modify_trip",
    "compare_trips",
    "recommend_trips",
    "list_trips",
    "get_trip",
    "save_trip",
    "rename_trip",
    "copy_trip",
    "delete_trip",
    "list_orders",
    "get_order_details",
    "estimate_fee",
    "prepare_booking",
    "prepare_refund",
    "prepare_change",
    "search_railway_knowledge",
    "get_knowledge_source",
)

_DISPLAY_TEXT: dict[str, str] = {
    "resolve_station": "解析车站",
    "search_trains": "查询车次",
    "get_train_details": "查询车次详情",
    "check_availability": "刷新余票",
    "plan_trip": "规划行程",
    "modify_trip": "修改行程草案",
    "compare_trips": "比较方案",
    "recommend_trips": "推荐方案",
    "list_trips": "查询已保存计划",
    "get_trip": "读取行程计划",
    "save_trip": "保存计划",
    "rename_trip": "重命名计划",
    "copy_trip": "复制计划",
    "delete_trip": "删除计划",
    "list_orders": "查询订单列表",
    "get_order_details": "查询订单详情",
    "estimate_fee": "试算费用",
    "prepare_booking": "准备购票报价",
    "prepare_refund": "准备退票报价",
    "prepare_change": "准备改签报价",
    "search_railway_knowledge": "检索铁路知识",
    "get_knowledge_source": "读取知识来源",
}

_TOOL_MODES: dict[str, ToolMode] = {
    name: (
        ToolMode.WRITE
        if name
        in {
            "save_trip",
            "rename_trip",
            "copy_trip",
            "delete_trip",
        }
        else ToolMode.READ
    )
    for name in ALL_TOOL_NAMES
}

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
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    @classmethod
    def create_default(
        cls,
        database: Any,
        *,
        clock: Callable[[], Any] = utc_now,
        settings: Settings | None = None,
        knowledge_service: KnowledgeToolService | None = None,
    ) -> ToolRegistry:
        registry = cls()
        railway = RailwayQueryService(database, clock=clock)
        planning = _build_planning_service(database, clock=clock)
        resolved_settings = settings or Settings()
        knowledge = knowledge_service or KnowledgeToolService.from_settings(
            database, resolved_settings, clock=clock
        )

        def plan_trip_handler(payload: Any, _context: AgentContext) -> BaseModel:
            request = PlanTripInput.model_validate(payload)
            result = planning.plan_trip(request.plan)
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

        delivered: dict[str, tuple[ToolMode, type[BaseModel], type[BaseModel], ToolHandler]] = {
            "resolve_station": (
                ToolMode.READ,
                ResolveStationInput,
                ResolveStationOutput,
                _railway_handler(railway.resolve_station),
            ),
            "search_trains": (
                ToolMode.READ,
                SearchTrainsInput,
                SearchTrainsOutput,
                _railway_handler(railway.search_trains),
            ),
            "get_train_details": (
                ToolMode.READ,
                GetTrainDetailsInput,
                GetTrainDetailsOutput,
                _railway_handler(railway.get_train_details),
            ),
            "check_availability": (
                ToolMode.READ,
                CheckAvailabilityInput,
                CheckAvailabilityOutput,
                _railway_handler(railway.check_availability),
            ),
            "plan_trip": (
                ToolMode.READ,
                PlanTripInput,
                PlanTripOutput,
                plan_trip_handler,
            ),
            "get_trip": (
                ToolMode.READ,
                tool_schemas.GetTripInput,
                tool_schemas.GetTripOutput,
                get_trip_handler,
            ),
            "search_railway_knowledge": (
                ToolMode.READ,
                SearchRailwayKnowledgeInput,
                SearchRailwayKnowledgeOutput,
                _railway_handler(knowledge.search_railway_knowledge),
            ),
            "get_knowledge_source": (
                ToolMode.READ,
                GetKnowledgeSourceInput,
                GetKnowledgeSourceOutput,
                _railway_handler(knowledge.get_knowledge_source),
            ),
        }
        schema_by_name: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
            "resolve_station": (ResolveStationInput, ResolveStationOutput),
            "search_trains": (SearchTrainsInput, SearchTrainsOutput),
            "get_train_details": (GetTrainDetailsInput, GetTrainDetailsOutput),
            "check_availability": (CheckAvailabilityInput, CheckAvailabilityOutput),
            "plan_trip": (PlanTripInput, PlanTripOutput),
            "modify_trip": (tool_schemas.ModifyTripInput, tool_schemas.ModifyTripOutput),
            "compare_trips": (tool_schemas.CompareTripsInput, tool_schemas.CompareTripsOutput),
            "recommend_trips": (
                tool_schemas.RecommendTripsInput,
                tool_schemas.RecommendTripsOutput,
            ),
            "list_trips": (tool_schemas.ListTripsInput, tool_schemas.ListTripsOutput),
            "get_trip": (tool_schemas.GetTripInput, tool_schemas.GetTripOutput),
            "save_trip": (tool_schemas.SaveTripInput, tool_schemas.SaveTripOutput),
            "rename_trip": (tool_schemas.RenameTripInput, tool_schemas.RenameTripOutput),
            "copy_trip": (tool_schemas.CopyTripInput, tool_schemas.CopyTripOutput),
            "delete_trip": (tool_schemas.DeleteTripInput, tool_schemas.DeleteTripOutput),
            "list_orders": (tool_schemas.ListOrdersInput, tool_schemas.ListOrdersOutput),
            "get_order_details": (
                tool_schemas.GetOrderDetailsInput,
                tool_schemas.GetOrderDetailsOutput,
            ),
            "estimate_fee": (tool_schemas.EstimateFeeInput, tool_schemas.EstimateFeeOutput),
            "prepare_booking": (
                tool_schemas.PrepareBookingInput,
                tool_schemas.PrepareBookingOutput,
            ),
            "prepare_refund": (
                tool_schemas.PrepareRefundInput,
                tool_schemas.PrepareRefundOutput,
            ),
            "prepare_change": (
                tool_schemas.PrepareChangeInput,
                tool_schemas.PrepareChangeOutput,
            ),
            "search_railway_knowledge": (
                SearchRailwayKnowledgeInput,
                SearchRailwayKnowledgeOutput,
            ),
            "get_knowledge_source": (
                GetKnowledgeSourceInput,
                GetKnowledgeSourceOutput,
            ),
        }
        for name in ALL_TOOL_NAMES:
            input_model, output_model = schema_by_name[name]
            if name in delivered:
                mode, delivered_input, delivered_output, handler = delivered[name]
                registry.register(
                    ToolSpec(
                        name=name,
                        display_text=_DISPLAY_TEXT[name],
                        mode=mode,
                        input_model=delivered_input,
                        output_model=delivered_output,
                        available=True,
                        unavailable_reason=None,
                        handler=handler,
                    )
                )
            else:
                registry.register(
                    ToolSpec(
                        name=name,
                        display_text=_DISPLAY_TEXT[name],
                        mode=_TOOL_MODES[name],
                        input_model=input_model,
                        output_model=output_model,
                        available=False,
                        unavailable_reason=_UNAVAILABLE_REASON,
                        handler=None,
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
) -> ToolRegistry:
    return ToolRegistry.create_default(
        database,
        clock=clock,
        settings=settings,
        knowledge_service=knowledge_service,
    )


def _build_planning_service(database: Any, *, clock: Callable[[], Any]) -> Any:
    from app.planning.service import PlanningService

    return PlanningService(database, clock=clock)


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
