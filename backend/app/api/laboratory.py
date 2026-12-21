"""算法实验室只读 REST：实验产物、NLP 预览、执行追踪与检索分析。"""

from __future__ import annotations

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, HTTPException, Query, Request

from app.api.trip_support import json_error
from app.core.config import Settings
from app.database.session import Database
from app.laboratory.errors import LaboratoryConversationNotFound, LaboratoryRunNotFound
from app.laboratory.experiments import (
    ExperimentArtifactInvalid,
    get_experiment,
    list_experiments,
)
from app.laboratory.nlp import preview_nlp
from app.laboratory.retrieval import get_conversation_retrieval
from app.laboratory.retrieval_search import search_knowledge_diagnostic
from app.laboratory.schemas import (
    ConversationTraceResponse,
    ExperimentDetail,
    ExperimentListResponse,
    NlpParseView,
    RetrievalReadResponse,
    RetrievalSearchResponse,
)
from app.laboratory.trace import get_conversation_trace
from app.nlp.service import SemanticService

router = APIRouter(tags=["laboratory"])


def _settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


@router.get(
    "/experiments",
    response_model=ExperimentListResponse,
    summary="只读列出实验产物与诊断信息",
)
def get_experiments(request: Request) -> ExperimentListResponse:
    return list_experiments(_settings(request).experiments_dir)


@router.get(
    "/experiments/{experiment_id}",
    response_model=ExperimentDetail,
    summary="只读读取单个实验配置、指标与反例",
)
def get_experiment_detail(
    request: Request,
    experiment_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> object:
    if not experiment_id or len(experiment_id) > 128:
        raise HTTPException(status_code=404, detail="实验不存在")
    try:
        detail = get_experiment(
            _settings(request).experiments_dir,
            experiment_id,
            limit=limit,
            offset=offset,
        )
    except ExperimentArtifactInvalid as error:
        return json_error(
            request, 422, "VALIDATION_ERROR", str(error), retryable=False
        )
    if detail is None:
        raise HTTPException(status_code=404, detail="实验不存在")
    return detail


@router.get(
    "/lab/nlp/parse",
    response_model=NlpParseView,
    summary="只读预览本轮语义解析与状态差异（不写会话）",
)
async def preview_nlp_parse(
    request: Request,
    text: Annotated[str, Query(min_length=1, max_length=2000)],
    conversation_id: Annotated[uuid.UUID | None, Query()] = None,
) -> NlpParseView:
    stripped = text.strip()
    if not stripped:
        raise HTTPException(status_code=422, detail="测试文本不能为空")
    service = cast(SemanticService, request.app.state.semantic_service)
    try:
        return await preview_nlp(
            _database(request),
            service,
            text=stripped,
            conversation_id=conversation_id,
        )
    except LaboratoryConversationNotFound as error:
        raise HTTPException(status_code=404, detail="会话不存在") from error


@router.get(
    "/lab/conversations/{conversation_id}/trace",
    response_model=ConversationTraceResponse,
    summary="只读读取会话最新或指定执行的真实任务追踪",
)
def get_trace(
    request: Request,
    conversation_id: uuid.UUID,
    run_id: Annotated[uuid.UUID | None, Query()] = None,
) -> ConversationTraceResponse:
    try:
        return get_conversation_trace(
            _database(request), conversation_id, run_id=run_id
        )
    except LaboratoryConversationNotFound as error:
        raise HTTPException(status_code=404, detail="会话不存在") from error
    except LaboratoryRunNotFound as error:
        raise HTTPException(status_code=404, detail="执行记录不存在") from error


@router.get(
    "/lab/conversations/{conversation_id}/retrieval",
    response_model=RetrievalReadResponse,
    summary="只读读取同轮真实检索分析快照",
)
def get_retrieval(
    request: Request,
    conversation_id: uuid.UUID,
    run_id: Annotated[uuid.UUID | None, Query()] = None,
) -> RetrievalReadResponse:
    try:
        return get_conversation_retrieval(
            _database(request), conversation_id, run_id=run_id
        )
    except LaboratoryConversationNotFound as error:
        raise HTTPException(status_code=404, detail="会话不存在") from error
    except LaboratoryRunNotFound as error:
        raise HTTPException(status_code=404, detail="执行记录不存在") from error


@router.get(
    "/lab/retrieval/search",
    response_model=RetrievalSearchResponse,
    summary="只读诊断检索：调用同一知识检索服务返回补全、各路排名与证据",
)
def run_retrieval_diagnostic(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=2000)],
) -> RetrievalSearchResponse:
    stripped = q.strip()
    if not stripped:
        raise HTTPException(status_code=422, detail="测试问题不能为空")
    registry = request.app.state.tool_registry
    analysis = search_knowledge_diagnostic(registry, stripped)
    return RetrievalSearchResponse(query=stripped, analysis=analysis)


__all__ = ["router"]
