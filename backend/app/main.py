from __future__ import annotations

import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.agent import models as _agent_models  # noqa: F401
from app.agent.knowledge_ask import KnowledgeAskUseCase
from app.agent.manager import RunManager
from app.agent.model import ChatModel, DeepSeekChatModel
from app.agent.tool_planner import TaskPlanner
from app.agent.tool_registry import ToolRegistry
from app.api.errors import error_response, http_exception_handler
from app.api.frontend import register_frontend
from app.api.router import api_router
from app.conversation import models as _conversation_models  # noqa: F401
from app.core.config import Settings
from app.database.session import Database
from app.nlp.service import SemanticService
from app.rag import models as _rag_models  # noqa: F401
from app.railway import models as _railway_models  # noqa: F401
from app.speech.service import SpeechService
from app.ticketing import models as _ticketing_models  # noqa: F401
from app.trips import models as _trips_models  # noqa: F401
from app.trips.seed import seed_passengers

logger = logging.getLogger("railmind")

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    chat_model: ChatModel | None = None,
    semantic_service: SemanticService | None = None,
    speech_service: SpeechService | None = None,
    tool_registry: ToolRegistry | None = None,
    tool_planner: TaskPlanner | None = None,
    max_read_concurrency: int = 4,
) -> FastAPI:
    resolved_settings = settings or Settings()
    resolved_database = database or Database(resolved_settings)
    resolved_semantic = semantic_service or SemanticService.from_settings(resolved_settings)
    resolved_speech = speech_service or SpeechService.from_settings(resolved_settings)
    resolved_tools = tool_registry or ToolRegistry.create_default(
        resolved_database, settings=resolved_settings
    )
    resolved_chat_model = chat_model or DeepSeekChatModel(resolved_settings)
    knowledge_ask = KnowledgeAskUseCase(resolved_tools, resolved_chat_model)
    run_manager = RunManager(
        resolved_database,
        resolved_chat_model,
        semantic_service=resolved_semantic,
        tool_registry=resolved_tools,
        tool_planner=tool_planner,
        max_read_concurrency=max_read_concurrency,
    )

    def _ensure_passengers_seeded() -> None:
        try:
            with resolved_database.session() as session:
                seed_passengers(session)
        except SQLAlchemyError as error:
            logger.warning("启动乘车人初始化跳过 error=%s", type(error).__name__)
        except Exception as error:  # pragma: no cover - 防御性兜底，不阻断启动
            logger.error("启动乘车人初始化失败 error=%s", type(error).__name__)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        run_manager.recover_startup()
        _ensure_passengers_seeded()
        try:
            yield
        finally:
            await run_manager.shutdown()
            resolved_database.dispose()

    app = FastAPI(title="RailMind", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.database = resolved_database
    app.state.run_manager = run_manager
    app.state.semantic_service = resolved_semantic
    app.state.speech_service = resolved_speech
    app.state.tool_registry = resolved_tools
    app.state.chat_model = resolved_chat_model
    app.state.knowledge_ask = knowledge_ask

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        incoming = request.headers.get("X-Request-ID", "")
        request_id = incoming if _REQUEST_ID_PATTERN.match(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        _exc: RequestValidationError,
    ) -> JSONResponse:
        return error_response(
            request,
            422,
            code="VALIDATION_ERROR",
            message="请求参数不合法",
            retryable=False,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "未处理异常 request_id=%s error=%s",
            request.state.request_id,
            type(exc).__name__,
        )
        return error_response(
            request,
            500,
            code="INTERNAL_ERROR",
            message="服务内部错误，请稍后重试",
            retryable=True,
        )

    app.include_router(api_router)
    register_frontend(app, resolved_settings)
    return app


app = create_app()
