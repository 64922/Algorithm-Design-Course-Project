from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent.errors import ErrorInfo, ModelFailure, error_for
from app.agent.model import ChatMessage, ChatModel, ModelChunk, TokenUsage
from app.agent.state import RunGone

logger = logging.getLogger("railmind")


def task_payload() -> dict[str, Any]:
    return {
        "task_id": "answer_generation",
        "tool": "deepseek_chat",
        "display_text": "生成回复",
    }


def token_usage_payload(
    usage: TokenUsage | None,
    model_name: str | None,
) -> dict[str, object] | None:
    resolved_model = usage.model if usage is not None and usage.model else model_name
    if usage is None and resolved_model is None:
        return None
    return {
        "model": resolved_model,
        "prompt_tokens": usage.prompt_tokens if usage is not None else None,
        "completion_tokens": usage.completion_tokens if usage is not None else None,
        "total_tokens": usage.total_tokens if usage is not None else None,
    }


async def next_chunk(stream: AsyncIterator[ModelChunk]) -> ModelChunk:
    return await anext(stream)


async def close_stream(stream: AsyncIterator[ModelChunk]) -> None:
    close = getattr(stream, "aclose", None)
    if not callable(close):
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            try:
                await asyncio.wait({task}, timeout=1.0)
            finally:
                if not task.done():
                    task.cancel()
                elif not task.cancelled():
                    _ = task.exception()
    except Exception:
        return


@dataclass
class StreamOutcome:
    accumulated: list[str] = field(default_factory=list)
    model_name: str | None = None
    usage: TokenUsage | None = None
    failure: ErrorInfo | None = None
    cancelled: bool = False


async def consume_answer_stream(
    model: ChatModel,
    messages: list[ChatMessage],
    *,
    run_id: uuid.UUID,
    cancel_event: asyncio.Event,
    emit_delta: Callable[[str], object],
    outcome: StreamOutcome | None = None,
) -> StreamOutcome:
    if outcome is None:
        outcome = StreamOutcome()
    stream: AsyncIterator[ModelChunk] | None = None
    try:
        stream = model.stream(messages)
        while True:
            next_task = asyncio.create_task(next_chunk(stream))
            cancel_task = asyncio.create_task(cancel_event.wait())
            done, _pending = await asyncio.wait(
                {next_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and cancel_task.result():
                next_task.cancel()
                await asyncio.gather(next_task, return_exceptions=True)
                outcome.cancelled = True
                break
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
            try:
                chunk = next_task.result()
            except StopAsyncIteration:
                break
            except ModelFailure as error:
                outcome.failure = error.info
                break
            except Exception as error:
                logger.warning(
                    "模型流异常 run_id=%s error=%s", run_id, type(error).__name__
                )
                outcome.failure = error_for("DEEPSEEK_UNAVAILABLE")
                break
            if chunk.model:
                outcome.model_name = chunk.model
            if chunk.usage is not None:
                outcome.usage = chunk.usage
                if outcome.model_name is None and chunk.usage.model:
                    outcome.model_name = chunk.usage.model
            if chunk.text:
                if cancel_event.is_set():
                    outcome.cancelled = True
                    break
                outcome.accumulated.append(chunk.text)
                emit_delta(chunk.text)
    except ModelFailure as error:
        outcome.failure = error.info
    except RunGone:
        raise
    except Exception as error:
        logger.warning(
            "模型调用异常 run_id=%s error=%s", run_id, type(error).__name__
        )
        outcome.failure = error_for("DEEPSEEK_UNAVAILABLE")
    finally:
        if stream is not None:
            await close_stream(stream)
    return outcome


__all__ = [
    "StreamOutcome",
    "close_stream",
    "consume_answer_stream",
    "next_chunk",
    "task_payload",
    "token_usage_payload",
]
