from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.agent import repository
from app.agent.events import TERMINAL_EVENT_TYPES, RunEvent
from app.agent.manager import RunManager
from app.agent.state import ResyncNotice
from app.database.session import Database

router = APIRouter(tags=["runs"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}
_SSE_KEEPALIVE_SECONDS = 15.0


class RunResultResponse(BaseModel):
    message_id: uuid.UUID
    citations: list[object]


class RunResponse(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    status: str
    message_id: uuid.UUID
    assistant_message_id: uuid.UUID | None
    last_sequence: int
    started_at: datetime
    finished_at: datetime | None
    token_usage: dict[str, Any] | None
    error_code: str | None
    result: RunResultResponse | None


class RunCancelResponse(BaseModel):
    id: uuid.UUID
    status: str


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _manager(request: Request) -> RunManager:
    return cast(RunManager, request.app.state.run_manager)


def _run_payload(detail: repository.RunDetail) -> RunResponse:
    run = detail.run
    result = (
        RunResultResponse(
            message_id=detail.assistant_message_id,
            citations=detail.assistant_citations,
        )
        if detail.assistant_message_id is not None
        else None
    )
    return RunResponse(
        id=run.id,
        conversation_id=run.conversation_id,
        status=run.status,
        message_id=run.message_id,
        assistant_message_id=detail.assistant_message_id,
        last_sequence=run.last_sequence,
        started_at=run.started_at,
        finished_at=run.finished_at,
        token_usage=run.token_usage,
        error_code=run.error_code,
        result=result,
    )


def parse_last_event_id(header: str | None, run_id: uuid.UUID) -> int | None:
    if not header:
        return 0
    raw = header.strip()
    if not raw:
        return 0
    prefix = f"{run_id}:"
    if not raw.startswith(prefix):
        return None
    parts = raw[len(prefix) :].split(":")
    if len(parts) == 1:
        sequence_part = parts[0]
    elif len(parts) == 2 and parts[1] == "resync":
        sequence_part = parts[0]
    else:
        return None
    if not re.fullmatch(r"[0-9]{1,20}", sequence_part):
        return None
    return int(sequence_part)


def format_sse(event: RunEvent) -> str:
    data = json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":"))
    return f"id: {event.event_id}\nevent: {event.type}\ndata: {data}\n\n"


@router.get(
    "/runs/{run_id}",
    response_model=RunResponse,
    summary="读取执行状态与结果引用",
)
def get_run(request: Request, run_id: uuid.UUID) -> RunResponse:
    detail = repository.get_run_detail(_database(request), run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="执行记录不存在")
    return _run_payload(detail)


@router.get(
    "/runs/{run_id}/events",
    summary="订阅执行事件 SSE",
)
async def stream_run_events(request: Request, run_id: uuid.UUID) -> StreamingResponse:
    database = _database(request)
    detail = repository.get_run_detail(database, run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="执行记录不存在")
    manager = _manager(request)
    after_sequence = parse_last_event_id(request.headers.get("Last-Event-ID"), run_id)
    if after_sequence is None:
        notice = ResyncNotice(
            run_id=run_id,
            last_sequence=detail.run.last_sequence,
            status=detail.run.status,
            reason="invalid_cursor",
        )
        return _resync_response(notice)
    subscription = manager.subscribe(run_id, after_sequence)
    if subscription is None:
        notice = ResyncNotice(
            run_id=run_id,
            last_sequence=detail.run.last_sequence,
            status=detail.run.status,
            reason="buffer_unavailable",
        )
        return _resync_response(notice)
    if subscription.resync is not None:
        return _resync_response(subscription.resync)

    async def event_stream() -> AsyncIterator[str]:
        try:
            for event in subscription.replay:
                yield format_sse(event)
                if event.type in TERMINAL_EVENT_TYPES:
                    return
            if subscription.done:
                return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    event = await asyncio.wait_for(
                        subscription.queue.get(),
                        timeout=_SSE_KEEPALIVE_SECONDS,
                    )
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield format_sse(event)
                if event.type in TERMINAL_EVENT_TYPES:
                    return
        finally:
            manager.unsubscribe(run_id, subscription)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def _resync_response(notice: ResyncNotice) -> StreamingResponse:
    async def single_event() -> AsyncIterator[str]:
        yield format_sse(notice.to_event())

    return StreamingResponse(
        single_event(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post(
    "/runs/{run_id}/cancel",
    response_model=RunCancelResponse,
    summary="停止执行",
)
async def cancel_run(request: Request, run_id: uuid.UUID) -> RunCancelResponse:
    status = await _manager(request).cancel(run_id)
    if status is None:
        raise HTTPException(status_code=404, detail="执行记录不存在")
    return RunCancelResponse(id=run_id, status=status)
