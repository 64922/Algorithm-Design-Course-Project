from __future__ import annotations

import uuid
from datetime import date
from typing import cast

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.errors import KnowledgeAskUnavailable
from app.agent.knowledge_ask import KnowledgeAskUseCase
from app.api.errors import request_id_for
from app.database.session import Database
from app.rag import dto
from app.rag import service as knowledge_service
from app.rag.errors import KnowledgeNotFound
from app.rag.qa_contracts import (
    KnowledgeAnswerResult,
    KnowledgeTurn,
)

router = APIRouter(tags=["knowledge"])


class CategoryResponse(BaseModel):
    name: str
    document_count: int
    available_count: int


class KnowledgeListItemResponse(BaseModel):
    id: uuid.UUID
    title: str
    publisher: str
    category: str
    scope: str
    version: str
    source_url: str
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: list[str]
    available: bool
    unavailable_reason: str | None


class KnowledgeListResponse(BaseModel):
    items: list[KnowledgeListItemResponse]
    categories: list[CategoryResponse]
    total: int


class KnowledgeChunkResponse(BaseModel):
    id: uuid.UUID
    parent_id: uuid.UUID | None
    section: str
    position: int
    location: str
    content: str
    related_ids: list[uuid.UUID]


class KnowledgeVersionResponse(BaseModel):
    id: uuid.UUID
    version: str
    enabled: bool
    available: bool
    verified_at: date | None
    effective_at: date | None
    expires_at: date | None
    unavailable_reason: str | None


class KnowledgeDetailResponse(BaseModel):
    id: uuid.UUID
    title: str
    publisher: str
    category: str
    scope: str
    version: str
    source_url: str
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    keywords: list[str]
    available: bool
    unavailable_reason: str | None
    chunks: list[KnowledgeChunkResponse]
    versions: list[KnowledgeVersionResponse]


class KnowledgeAskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    history: list[KnowledgeTurn] = Field(default_factory=list, max_length=12)

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("问题不能为空")
        return stripped


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _list_item_payload(item: dto.KnowledgeListItem) -> KnowledgeListItemResponse:
    return KnowledgeListItemResponse(
        id=item.id,
        title=item.title,
        publisher=item.publisher,
        category=item.category,
        scope=item.scope,
        version=item.version,
        source_url=item.source_url,
        effective_at=item.effective_at,
        expires_at=item.expires_at,
        verified_at=item.verified_at,
        keywords=list(item.keywords),
        available=item.available,
        unavailable_reason=item.unavailable_reason,
    )


def _list_payload(result: dto.KnowledgeList) -> KnowledgeListResponse:
    return KnowledgeListResponse(
        items=[_list_item_payload(item) for item in result.items],
        categories=[
            CategoryResponse(
                name=item.name,
                document_count=item.document_count,
                available_count=item.available_count,
            )
            for item in result.categories
        ],
        total=result.total,
    )


def _detail_payload(detail: dto.KnowledgeDetail) -> KnowledgeDetailResponse:
    return KnowledgeDetailResponse(
        id=detail.id,
        title=detail.title,
        publisher=detail.publisher,
        category=detail.category,
        scope=detail.scope,
        version=detail.version,
        source_url=detail.source_url,
        effective_at=detail.effective_at,
        expires_at=detail.expires_at,
        verified_at=detail.verified_at,
        keywords=list(detail.keywords),
        available=detail.available,
        unavailable_reason=detail.unavailable_reason,
        chunks=[
            KnowledgeChunkResponse(
                id=chunk.id,
                parent_id=chunk.parent_id,
                section=chunk.section,
                position=chunk.position,
                location=chunk.location,
                content=chunk.content,
                related_ids=list(chunk.related_ids),
            )
            for chunk in detail.chunks
        ],
        versions=[
            KnowledgeVersionResponse(
                id=version.id,
                version=version.version,
                enabled=version.enabled,
                available=version.available,
                verified_at=version.verified_at,
                effective_at=version.effective_at,
                expires_at=version.expires_at,
                unavailable_reason=version.unavailable_reason,
            )
            for version in detail.versions
        ],
    )


@router.get(
    "/knowledge",
    response_model=KnowledgeListResponse,
    summary="按分类或关键词浏览铁路知识文档",
)
def list_knowledge(
    request: Request,
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
) -> KnowledgeListResponse:
    database = _database(request)
    with database.session() as session:
        result = knowledge_service.list_knowledge(session, category=category, q=q)
        return _list_payload(result)


@router.get(
    "/knowledge/{document_id}",
    response_model=KnowledgeDetailResponse,
    summary="读取知识文档原文、元数据与历史版本",
)
def get_knowledge(
    request: Request,
    document_id: uuid.UUID,
    version: str | None = Query(default=None),
) -> KnowledgeDetailResponse:
    database = _database(request)
    try:
        with database.session() as session:
            detail = knowledge_service.get_knowledge(session, document_id, version=version)
            return _detail_payload(detail)
    except KnowledgeNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post(
    "/knowledge/ask",
    response_model=KnowledgeAnswerResult,
    summary="基于已核验铁路知识证据回答提问",
)
async def ask_knowledge(
    request: Request, payload: KnowledgeAskRequest
) -> KnowledgeAnswerResult:
    use_case = cast(KnowledgeAskUseCase, request.app.state.knowledge_ask)
    try:
        return await use_case.ask(
            payload.question,
            payload.history,
            request_id=request_id_for(request),
        )
    except KnowledgeAskUnavailable as error:
        raise HTTPException(status_code=503, detail=error.message) from error
