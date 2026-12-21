"""行程 REST 共享辅助：应用装配依赖、统一错误体与画布重建。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import cast

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.errors import error_body, request_id_for
from app.conversation.trip_binding import (  # noqa: F401  # REST 路由复用绑定辅助
    bound_to_trip,
    clear_conversation_binding,
    conversation_refs,
    matching_states,
    sync_conversation_binding,
)
from app.core.config import Settings
from app.core.time import utc_now
from app.database.session import Database
from app.planning.canvas import CanvasData
from app.railway.service import RailwayQueryService
from app.trips.canvas_view import plan_source, stops_lookup, trip_canvas
from app.trips.schemas import TripPlan


class TripGetResponse(BaseModel):
    plan: TripPlan
    revision: int
    canvas: CanvasData | None = None


def database_of(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def railway_of(request: Request) -> RailwayQueryService:
    """复用应用装配的工具注册表在线客户端/设置，保证 REST 与对话来源一致。"""

    database = database_of(request)
    registry = getattr(request.app.state, "tool_registry", None)
    railway = getattr(registry, "railway", None)
    if isinstance(railway, RailwayQueryService):
        return railway
    settings = cast(Settings, request.app.state.settings)
    return RailwayQueryService(database, settings=settings)


def clock_of(request: Request) -> Callable[[], datetime]:
    registry = getattr(request.app.state, "tool_registry", None)
    clock = getattr(registry, "clock", None)
    source = clock if callable(clock) else utc_now

    def current() -> datetime:
        value = source()
        return value if isinstance(value, datetime) else utc_now()

    return current


def json_error(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool,
    extra: dict[str, object] | None = None,
) -> JSONResponse:
    body = error_body(code, message, retryable, request_id_for(request))
    if extra:
        error = cast(dict[str, object], body["error"])
        error.update(extra)
    return JSONResponse(status_code=status_code, content=body)


__all__ = [
    "TripGetResponse",
    "bound_to_trip",
    "clear_conversation_binding",
    "clock_of",
    "conversation_refs",
    "database_of",
    "json_error",
    "matching_states",
    "plan_source",
    "railway_of",
    "stops_lookup",
    "sync_conversation_binding",
    "trip_canvas",
]
