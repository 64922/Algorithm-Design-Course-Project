"""只读知识工具服务：search_railway_knowledge 与 get_knowledge_source。

所有方法只读取数据库或本地索引文件；检索正文只作为数据返回，
不解析为指令、不触发任何写操作或交易。
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.time import to_utc, utc_now
from app.database.session import Database
from app.rag.availability import availability, can_expose_chunks, today_in_shanghai
from app.rag.errors import (
    KnowledgeIndexInvalid,
    KnowledgeIndexUnavailable,
    KnowledgeValidationError,
)
from app.rag.index_store import load_corpus_snapshot, load_index
from app.rag.model_runtime import (
    BgeEncoder,
    BgeReranker,
    QueryEncoder,
    Reranker,
)
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.rag.retrieval import DEFAULT_MIN_VECTOR_SIMILARITY, run_retrieval
from app.rag.tool_schemas import (
    GetKnowledgeSourceInput,
    GetKnowledgeSourceOutput,
    KnowledgeSourceData,
    RelatedClause,
    SearchRailwayKnowledgeData,
    SearchRailwayKnowledgeInput,
    SearchRailwayKnowledgeOutput,
    ToolError,
    ToolStatus,
)

logger = logging.getLogger("railmind.rag.tools")


def _unavailable(message: str, code: str, *, retryable: bool) -> ToolError:
    return ToolError(code=code, message=message, retryable=retryable)


class KnowledgeToolService:
    """绑定数据库、索引目录、编码器、重排器与时钟的只读知识工具。"""

    def __init__(
        self,
        database: Database,
        *,
        index_dir: Path,
        encoder: QueryEncoder,
        reranker: Reranker,
        clock: Callable[[], datetime] = utc_now,
        min_vector_similarity: float = DEFAULT_MIN_VECTOR_SIMILARITY,
    ) -> None:
        self._database = database
        self._index_dir = Path(index_dir)
        self._encoder = encoder
        self._reranker = reranker
        self._clock = clock
        self._min_vector_similarity = min_vector_similarity

    @classmethod
    def from_settings(
        cls,
        database: Database,
        settings: Settings,
        *,
        encoder: QueryEncoder | None = None,
        reranker: Reranker | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> KnowledgeToolService:
        return cls(
            database,
            index_dir=settings.knowledge_index_dir,
            encoder=(
                encoder
                if encoder is not None
                else BgeEncoder(settings.knowledge_embedding_model_dir)
            ),
            reranker=(
                reranker
                if reranker is not None
                else BgeReranker(settings.knowledge_reranker_model_dir)
            ),
            clock=clock,
        )

    def search_railway_knowledge(
        self, payload: SearchRailwayKnowledgeInput
    ) -> SearchRailwayKnowledgeOutput:
        try:
            index = load_index(self._index_dir)
        except KnowledgeIndexUnavailable:
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "铁路知识索引尚未构建，无法检索；请先构建索引",
                    "KNOWLEDGE_INDEX_UNAVAILABLE",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )
        except KnowledgeIndexInvalid:
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "铁路知识索引校验失败，已拒绝使用；请重新构建索引",
                    "KNOWLEDGE_INDEX_INVALID",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )

        try:
            with self._database.session() as session:
                snapshot = load_corpus_snapshot(session)
        except KnowledgeValidationError:
            logger.warning("knowledge corpus validation failed during retrieval")
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "当前知识库资料校验失败，无法确认索引版本；请重新构建索引",
                    "KNOWLEDGE_INDEX_STALE",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )
        except SQLAlchemyError as error:
            logger.warning("knowledge database unavailable: %s", type(error).__name__)
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "知识库暂不可用，请稍后重试",
                    "KNOWLEDGE_BASE_UNAVAILABLE",
                    retryable=True,
                ),
                missing_fields=[],
                degraded=False,
            )

        if snapshot.fingerprint != index.manifest.corpus_fingerprint:
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "铁路知识索引与当前知识库版本不一致，请重新构建索引",
                    "KNOWLEDGE_INDEX_STALE",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )

        try:
            queried_at = to_utc(self._clock())
            conditions = payload.conditions or {}
            run = run_retrieval(
                index=index,
                resolved_query=payload.resolved_query,
                conditions=conditions,
                category=payload.category,
                encoder=self._encoder,
                reranker=self._reranker,
                today=today_in_shanghai(queried_at),
                queried_at=queried_at,
                min_vector_similarity=self._min_vector_similarity,
            )
            data = SearchRailwayKnowledgeData(
                original_query=payload.original_query,
                resolved_query=payload.resolved_query,
                category=payload.category,
                conditions=conditions,
                items=list(run.items),
                sufficiency=run.sufficiency,
                timings_ms=run.timings,
                queried_at=queried_at,
                degraded_reasons=list(run.degraded_reasons),
                index_generation=index.generation,
                embedding_model=index.manifest.embedding.model,
                trace=run.trace,
            )
        except Exception as error:
            logger.error("knowledge search failed: %s", type(error).__name__)
            return SearchRailwayKnowledgeOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_unavailable(
                    "知识检索处理失败，请稍后重试",
                    "KNOWLEDGE_SEARCH_FAILED",
                    retryable=True,
                ),
                missing_fields=[],
                degraded=False,
            )

        if run.sufficiency.requires_clarification:
            status = ToolStatus.NEEDS_INPUT
            missing_fields = list(run.sufficiency.missing_fields)
        elif not run.items:
            status = ToolStatus.NO_RESULT
            missing_fields = []
        else:
            status = ToolStatus.SUCCESS
            missing_fields = []
        return SearchRailwayKnowledgeOutput(
            status=status,
            data=data,
            error=None,
            missing_fields=missing_fields,
            degraded=bool(run.degraded_reasons),
        )

    def get_knowledge_source(
        self, payload: GetKnowledgeSourceInput
    ) -> GetKnowledgeSourceOutput:
        started = time.perf_counter()
        try:
            queried_at = to_utc(self._clock())
            with self._database.session() as session:
                return self._get_source(session, payload, queried_at, started)
        except SQLAlchemyError as error:
            logger.warning("knowledge source unavailable: %s", type(error).__name__)
            return GetKnowledgeSourceOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "知识库暂不可用，请稍后重试",
                    "KNOWLEDGE_SOURCE_UNAVAILABLE",
                    retryable=True,
                ),
                missing_fields=[],
                degraded=False,
            )
        except Exception as error:
            logger.error("knowledge source failed: %s", type(error).__name__)
            return GetKnowledgeSourceOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_unavailable(
                    "知识原文读取失败，请稍后重试",
                    "KNOWLEDGE_SOURCE_FAILED",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )

    def _get_source(
        self,
        session: Session,
        payload: GetKnowledgeSourceInput,
        queried_at: datetime,
        started: float,
    ) -> GetKnowledgeSourceOutput:
        chunk = session.get(KnowledgeChunk, payload.chunk_id)
        if chunk is None:
            return GetKnowledgeSourceOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        document = session.get(KnowledgeDocument, chunk.document_id)
        if document is None or document.version != payload.version:
            return GetKnowledgeSourceOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        if not can_expose_chunks(document):
            return GetKnowledgeSourceOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable(
                    "该知识版本未启用或尚未完成人工核验，无法读取原文",
                    "KNOWLEDGE_SOURCE_UNAVAILABLE",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )

        available, reason = availability(document, today_in_shanghai(queried_at))
        rows = list(
            session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
            )
        )
        by_id = {row.id: row for row in rows}
        related_clauses: list[RelatedClause] = []
        seen_related: set[uuid.UUID] = set()

        def add_related(
            row: KnowledgeChunk | None, relation: Literal["PARENT", "CHILD", "RELATED"]
        ) -> None:
            if row is None or row.document_id != document.id or row.id in seen_related:
                return
            seen_related.add(row.id)
            related_clauses.append(
                RelatedClause(
                    relation=relation,
                    chunk_id=row.id,
                    position=row.position,
                    section=row.section,
                    location=row.location,
                    content=row.content,
                )
            )

        if chunk.parent_id is not None:
            add_related(by_id.get(chunk.parent_id), "PARENT")
        children = sorted(
            (row for row in rows if row.parent_id == chunk.id),
            key=lambda row: (row.position, row.id.hex),
        )
        for child in children:
            add_related(child, "CHILD")
        parsed_related_ids: list[uuid.UUID] = []
        for raw_id in chunk.related_ids:
            try:
                target_id = uuid.UUID(str(raw_id))
            except ValueError:
                continue
            parsed_related_ids.append(target_id)
            add_related(by_id.get(target_id), "RELATED")

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        data = KnowledgeSourceData(
            chunk_id=chunk.id,
            version=document.version,
            document_id=document.id,
            title=document.title,
            publisher=document.publisher,
            category=document.category,
            scope=document.scope,
            source_url=document.source_url,
            effective_at=document.effective_at,
            expires_at=document.expires_at,
            verified_at=document.verified_at,
            available=available,
            unavailable_reason=reason,
            verification_status="VERIFIED",
            section=chunk.section,
            position=chunk.position,
            location=chunk.location,
            content=chunk.content,
            parent_id=chunk.parent_id,
            related_ids=parsed_related_ids,
            related_clauses=related_clauses,
            rank=None,
            elapsed_ms=elapsed_ms,
            queried_at=queried_at,
            degraded_reasons=[],
        )
        return GetKnowledgeSourceOutput(
            status=ToolStatus.SUCCESS,
            data=data,
            error=None,
            missing_fields=[],
            degraded=False,
        )
