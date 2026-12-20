from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.agent import repository
from app.agent.errors import ErrorInfo, ModelFailure, error_for
from app.agent.events import RunEvent, make_event
from app.agent.model import (
    SYSTEM_INSTRUCTION,
    ChatMessage,
    ChatModel,
    ModelChunk,
    TokenUsage,
)
from app.agent.state import ResyncNotice, RunGone, RunState, Subscription
from app.database.session import Database
from app.nlp.context import build_semantic_context
from app.nlp.service import SemanticService

logger = logging.getLogger("railmind")

TASK_ID = "answer_generation"
TASK_TOOL = "deepseek_chat"
TASK_DISPLAY_TEXT = "生成回复"


def _task_payload() -> dict[str, Any]:
    return {
        "task_id": TASK_ID,
        "tool": TASK_TOOL,
        "display_text": TASK_DISPLAY_TEXT,
    }


def _token_usage_payload(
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


async def _next_chunk(stream: AsyncIterator[ModelChunk]) -> ModelChunk:
    return await anext(stream)


async def _close_stream(stream: AsyncIterator[ModelChunk]) -> None:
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


class RunManager:
    def __init__(
        self,
        database: Database,
        model: ChatModel,
        *,
        semantic_service: SemanticService | None = None,
        max_events: int = 512,
        max_states: int = 128,
        cancel_grace_seconds: float = 5.0,
    ) -> None:
        if max_events < 1 or max_states < 1:
            raise ValueError("事件缓冲上限与状态上限必须大于 0")
        self.database = database
        self._model = model
        self._semantic_service = semantic_service
        self.max_events = max_events
        self.max_states = max_states
        self.cancel_grace_seconds = cancel_grace_seconds
        self._states: dict[uuid.UUID, RunState] = {}
        self._shutting_down = False

    def set_model(self, model: ChatModel) -> None:
        self._model = model

    def set_semantic_service(self, semantic_service: SemanticService | None) -> None:
        self._semantic_service = semantic_service

    async def _parse_semantics(
        self,
        run_id: uuid.UUID,
        context: repository.RunContext,
        state: RunState,
    ) -> tuple[str, bool]:
        """在回答生成前执行第二层语义解析；异常降级，取消不阻塞。"""

        if self._semantic_service is None:
            return "", False
        content = context.messages[-1].content if context.messages else ""
        parse_task = asyncio.create_task(
            self._semantic_service.parse(
                content,
                session_time=context.created_at,
                revision=context.state_revision,
            )
        )
        cancel_task = asyncio.create_task(state.cancel_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {parse_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and cancel_task.result():
                parse_task.cancel()
                await asyncio.gather(parse_task, return_exceptions=True)
                return "", True
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
            try:
                result = await parse_task
            except asyncio.CancelledError:
                return "", state.cancel_event.is_set()
            except Exception as error:
                logger.warning(
                    "语义解析异常 run_id=%s error=%s", run_id, type(error).__name__
                )
                return build_semantic_context(None, reason="SEMANTIC_PARSE_FAILED"), False
            try:
                return build_semantic_context(result), False
            except Exception as error:
                logger.warning(
                    "语义上下文构建异常 run_id=%s error=%s", run_id, type(error).__name__
                )
                return build_semantic_context(None, reason="SEMANTIC_CONTEXT_FAILED"), False
        except asyncio.CancelledError:
            parse_task.cancel()
            cancel_task.cancel()
            await asyncio.gather(parse_task, cancel_task, return_exceptions=True)
            raise

    def recover_startup(self) -> int:
        try:
            return repository.recover_interrupted_runs(self.database)
        except SQLAlchemyError as error:
            logger.warning("启动执行恢复跳过 error=%s", type(error).__name__)
            return 0

    def start(self, run_id: uuid.UUID) -> None:
        if self._shutting_down:
            return
        existing = self._states.get(run_id)
        if existing is not None:
            return
        record = repository.get_run_record(self.database, run_id)
        if record is None or record.status != "PENDING":
            return
        state = RunState(run_id, self.max_events)
        self._states[run_id] = state
        state.task = asyncio.create_task(
            self._execute(run_id),
            name=f"railmind-run-{run_id}",
        )

    def subscribe(self, run_id: uuid.UUID, after_sequence: int) -> Subscription | None:
        state = self._states.get(run_id)
        if state is None:
            return None
        if after_sequence > state.last_sequence:
            notice = ResyncNotice(
                run_id=run_id,
                last_sequence=state.last_sequence,
                status=self._status_for(state),
                reason="invalid_cursor",
            )
            return Subscription(
                run_id=run_id,
                queue=asyncio.Queue(),
                replay=[],
                done=True,
                resync=notice,
            )
        oldest = state.first_sequence()
        if oldest is not None and after_sequence + 1 < oldest:
            notice = ResyncNotice(
                run_id=run_id,
                last_sequence=state.last_sequence,
                status=self._status_for(state),
                reason="buffer_overflow",
            )
            return Subscription(
                run_id=run_id,
                queue=asyncio.Queue(),
                replay=[],
                done=True,
                resync=notice,
            )
        replay = [event for event in state.events if event.sequence > after_sequence]
        queue: asyncio.Queue[RunEvent] = asyncio.Queue()
        state.subscribers.add(queue)
        return Subscription(
            run_id=run_id,
            queue=queue,
            replay=replay,
            done=state.done,
        )

    def unsubscribe(self, run_id: uuid.UUID, subscription: Subscription) -> None:
        state = self._states.get(run_id)
        if state is not None:
            state.subscribers.discard(subscription.queue)

    async def cancel(self, run_id: uuid.UUID) -> str | None:
        record = repository.get_run_record(self.database, run_id)
        if record is None:
            return None
        if record.status in repository.TERMINAL_STATUSES:
            return record.status
        state = self._states.get(run_id)
        if state is None:
            repository.finalize_run(
                self.database, run_id, status="CANCELLED", error_code=None,
                token_usage=record.token_usage, last_sequence=record.last_sequence,
            )
            return "CANCELLED"
        if state.done:
            updated = repository.get_run_record(self.database, run_id)
            return updated.status if updated is not None else "CANCELLED"
        state.cancel_event.set()
        task = state.task
        if task is not None and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=self.cancel_grace_seconds
                )
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except asyncio.CancelledError:
                pass
        updated = repository.get_run_record(self.database, run_id)
        return updated.status if updated is not None else None

    async def shutdown(self) -> None:
        self._shutting_down = True
        tasks: list[asyncio.Task[None]] = []
        for state in list(self._states.values()):
            state.cancel_event.set()
            if state.task is not None:
                tasks.append(state.task)
        if not tasks:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=3.0,
            )
        except TimeoutError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _status_for(self, state: RunState) -> str:
        if state.done and state.terminal_status is not None:
            return state.terminal_status
        record = repository.get_run_record(self.database, state.run_id)
        return record.status if record is not None else "UNKNOWN"

    def _state(self, run_id: uuid.UUID) -> RunState:
        state = self._states.get(run_id)
        if state is None:
            raise RunGone()
        return state

    def _abandon(self, state: RunState) -> None:
        state.done = True
        state.task = None

    def _emit(self, run_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> RunEvent:
        state = self._state(run_id)
        sequence = state.last_sequence + 1
        if not repository.update_last_sequence(self.database, run_id, sequence):
            state.done = True
            raise RunGone()
        event = make_event(run_id, sequence, event_type, payload)
        state.append(event)
        return event

    def _emit_terminal(
        self,
        run_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        *,
        status: str,
        error_code: str | None,
        token_usage: dict[str, object] | None,
    ) -> RunEvent:
        state = self._state(run_id)
        sequence = state.last_sequence + 1
        if not repository.finalize_run(
            self.database,
            run_id,
            status=status,
            error_code=error_code,
            token_usage=token_usage,
            last_sequence=sequence,
        ):
            state.done = True
            raise RunGone()
        event = make_event(run_id, sequence, event_type, payload)
        state.append(event)
        return event

    async def _finish_cancelled(
        self, run_id: uuid.UUID, content: str, token_usage: dict[str, object] | None
    ) -> None:
        self._emit(run_id, "task.cancelled", _task_payload())
        assistant_id = await self._persist_and_complete(run_id, content, status="CANCELLED")
        payload: dict[str, Any] = {"status": "CANCELLED"}
        if assistant_id is not None:
            payload["assistant_message_id"] = assistant_id
        self._emit_terminal(
            run_id, "run.cancelled", payload, status="CANCELLED",
            error_code=None, token_usage=token_usage,
        )

    async def _execute(self, run_id: uuid.UUID) -> None:
        state = self._state(run_id)
        assistant_message_id = repository.assistant_message_id(run_id)
        accumulated: list[str] = []
        model_name: str | None = None
        usage: TokenUsage | None = None
        try:
            context = repository.load_context(self.database, run_id)
            if context is None:
                self._abandon(state)
                return
            if not repository.mark_running(self.database, run_id):
                self._abandon(state)
                return
            self._emit(
                run_id,
                "run.started",
                {
                    "status": "RUNNING",
                    "conversation_id": str(context.conversation_id),
                    "message_id": str(context.message_id),
                },
            )
            self._emit(run_id, "task.started", _task_payload())
            cancelled = False
            failure: ErrorInfo | None = None

            if state.cancel_event.is_set():
                cancelled = True
            else:
                semantic_suffix, semantic_cancelled = await self._parse_semantics(
                    run_id, context, state
                )
                if semantic_cancelled or state.cancel_event.is_set():
                    cancelled = True
                else:
                    messages = [
                        ChatMessage(
                            role="system", content=SYSTEM_INSTRUCTION + semantic_suffix
                        ),
                        *context.messages,
                    ]
                    stream: AsyncIterator[ModelChunk] | None = None
                    try:
                        stream = self._model.stream(messages)
                        while True:
                            next_task = asyncio.create_task(_next_chunk(stream))
                            cancel_task = asyncio.create_task(state.cancel_event.wait())
                            done, _pending = await asyncio.wait(
                                {next_task, cancel_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if cancel_task in done and cancel_task.result():
                                next_task.cancel()
                                await asyncio.gather(next_task, return_exceptions=True)
                                cancelled = True
                                break
                            cancel_task.cancel()
                            await asyncio.gather(cancel_task, return_exceptions=True)
                            try:
                                chunk = next_task.result()
                            except StopAsyncIteration:
                                break
                            except ModelFailure as error:
                                failure = error.info
                                break
                            except Exception as error:
                                logger.warning(
                                    "模型流异常 run_id=%s error=%s",
                                    run_id,
                                    type(error).__name__,
                                )
                                failure = error_for("DEEPSEEK_UNAVAILABLE")
                                break
                            if chunk.model:
                                model_name = chunk.model
                            if chunk.usage is not None:
                                usage = chunk.usage
                                if model_name is None and chunk.usage.model:
                                    model_name = chunk.usage.model
                            if chunk.text:
                                if state.cancel_event.is_set():
                                    cancelled = True
                                    break
                                accumulated.append(chunk.text)
                                self._emit(
                                    run_id,
                                    "message.delta",
                                    {
                                        "message_id": str(assistant_message_id),
                                        "text": chunk.text,
                                    },
                                )
                    except ModelFailure as error:
                        failure = error.info
                    except RunGone:
                        raise
                    except Exception as error:
                        logger.warning(
                            "模型调用异常 run_id=%s error=%s",
                            run_id,
                            type(error).__name__,
                        )
                        failure = error_for("DEEPSEEK_UNAVAILABLE")
                    finally:
                        if stream is not None:
                            await _close_stream(stream)

            if state.cancel_event.is_set() and failure is None:
                cancelled = True
            content = "".join(accumulated)
            token_usage = _token_usage_payload(usage, model_name)

            if cancelled:
                await self._finish_cancelled(run_id, content, token_usage)
            elif failure is not None:
                logger.warning(
                    "模型执行失败 run_id=%s code=%s",
                    run_id,
                    failure.code,
                )
                failed_payload = {**_task_payload(), "error": failure.to_payload()}
                self._emit(run_id, "task.failed", failed_payload)
                assistant_final_id = await self._persist_and_complete(
                    run_id,
                    content,
                    status="FAILED",
                )
                payload: dict[str, Any] = {
                    "status": "FAILED",
                    "error": failure.to_payload(),
                }
                if assistant_final_id is not None:
                    payload["assistant_message_id"] = str(assistant_final_id)
                self._emit_terminal(
                    run_id,
                    "run.failed",
                    payload,
                    status="FAILED",
                    error_code=failure.code,
                    token_usage=token_usage,
                )
            else:
                self._emit(run_id, "task.completed", _task_payload())
                assistant_final_id = await self._persist_and_complete(
                    run_id,
                    content,
                    status="COMPLETED",
                )
                payload = {"status": "COMPLETED"}
                if assistant_final_id is not None:
                    payload["assistant_message_id"] = str(assistant_final_id)
                self._emit_terminal(
                    run_id,
                    "run.completed",
                    payload,
                    status="COMPLETED",
                    error_code=None,
                    token_usage=token_usage,
                )
        except RunGone:
            self._abandon(state)
        except asyncio.CancelledError:
            if state.done:
                self._abandon(state)
            else:
                try:
                    await self._finish_cancelled(
                        run_id,
                        "".join(accumulated),
                        _token_usage_payload(usage, model_name),
                    )
                except Exception as error:
                    if not isinstance(error, RunGone):
                        logger.error(
                            "取消收尾异常 run_id=%s error=%s",
                            run_id,
                            type(error).__name__,
                        )
                    self._abandon(state)
            raise
        except Exception as error:
            logger.error("执行异常 run_id=%s error=%s", run_id, type(error).__name__)
            try:
                failure = error_for("DEEPSEEK_UNAVAILABLE")
                self._emit_terminal(
                    run_id,
                    "run.failed",
                    {"status": "FAILED", "error": failure.to_payload()},
                    status="FAILED",
                    error_code=failure.code,
                    token_usage=None,
                )
            except Exception:
                self._abandon(state)
        finally:
            state.task = None
            for stale_id, stale in list(self._states.items()):
                if len(self._states) <= self.max_states:
                    break
                if stale.done and stale.task is None and not stale.subscribers:
                    del self._states[stale_id]

    async def _persist_and_complete(
        self, run_id: uuid.UUID, content: str, *, status: str
    ) -> str | None:
        if not content.strip():
            return None
        persisted_id = repository.persist_assistant_message(
            self.database, run_id, content=content, status=status, citations=[]
        )
        if persisted_id is None:
            raise RunGone()
        payload: dict[str, Any] = {
            "message_id": str(persisted_id),
            "citations": [],
            "status": status,
        }
        self._emit(run_id, "message.completed", payload)
        return str(persisted_id)
