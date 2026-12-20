from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.agent import repository
from app.agent.errors import ErrorInfo, error_for
from app.agent.events import RunEvent, make_event
from app.agent.execution_store import (
    RunExecutionTrace,
    TaskExecutionRecord,
    list_tool_executions,
)
from app.agent.manager_lifecycle import (
    cancel_run,
    shutdown_runs,
    subscribe_run,
    unsubscribe_run,
)
from app.agent.model import SYSTEM_INSTRUCTION, ChatMessage, ChatModel, TokenUsage
from app.agent.semantic_stage import (
    SemanticStageOutcome,
    execute_semantic_stage,
    semantic_focus_snapshot,
)
from app.agent.state import RunGone, RunState, Subscription
from app.agent.streaming import (
    StreamOutcome,
    consume_answer_stream,
    task_payload,
    token_usage_payload,
)
from app.agent.tool_planner import DeterministicToolPlanner, TaskPlanner
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_stage import execute_tool_stage
from app.conversation.context_builder import (
    ContextBundle,
    ContextMessage,
    ContextRequest,
    KnowledgeEvidence,
    build_context,
    render_context_sections,
)
from app.conversation.state_tracker import evolve_conversation_state
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService

logger = logging.getLogger("railmind")


class RunManager:
    def __init__(
        self,
        database: Database,
        model: ChatModel,
        *,
        semantic_service: SemanticService | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_planner: TaskPlanner | None = None,
        max_read_concurrency: int = 4,
        max_events: int = 512,
        max_states: int = 128,
        cancel_grace_seconds: float = 5.0,
    ) -> None:
        if max_events < 1 or max_states < 1:
            raise ValueError("事件缓冲上限与状态上限必须大于 0")
        self.database = database
        self._model = model
        self._semantic_service = semantic_service
        self._tool_registry = tool_registry or create_tool_registry(database)
        self._tool_planner = tool_planner or DeterministicToolPlanner()
        self._max_read_concurrency = max_read_concurrency
        self._tool_scheduler = ToolScheduler(
            database, self._tool_registry, max_read_concurrency=max_read_concurrency
        )
        self.max_events = max_events
        self.max_states = max_states
        self.cancel_grace_seconds = cancel_grace_seconds
        self._states: dict[uuid.UUID, RunState] = {}
        self._semantic_results: dict[uuid.UUID, ParseResult] = {}
        self._shutting_down = False

    def semantic_result(self, run_id: uuid.UUID) -> ParseResult | None:
        """返回本执行内存中的最近语义解析结果（供状态追踪/实验室/测试消费）。"""
        return self._semantic_results.get(run_id)

    def _build_context_bundle(
        self,
        context: repository.RunContext,
        semantic_result: ParseResult | None,
        knowledge_items: tuple[KnowledgeEvidence, ...],
    ) -> ContextBundle:
        try:
            snapshot = repository.load_state_snapshot(
                self.database, context.conversation_id
            )
        except SQLAlchemyError as error:
            logger.warning("读取会话状态失败，使用空上下文 error=%s", type(error).__name__)
            snapshot = repository.StateSnapshot({}, {}, None, [], 1)
        try:
            trip_context, confirmed_facts = repository.load_bound_trip(
                self.database, snapshot
            )
        except SQLAlchemyError as error:
            logger.warning("读取绑定行程失败 error=%s", type(error).__name__)
            trip_context, confirmed_facts = None, {}
        evolution = evolve_conversation_state(
            focus=snapshot.focus,
            slots=snapshot.slots,
            summary=snapshot.summary,
            result_refs=snapshot.result_refs,
            parse_result=semantic_result,
            confirmed_plan=confirmed_facts or None,
        )
        intents = (
            [item.value for item in semantic_result.business_intents]
            if semantic_result is not None
            else []
        )
        messages = [
            ContextMessage(role=message.role, content=message.content)
            for message in context.messages
            if message.role in {"user", "assistant"}
        ]
        request = ContextRequest(
            input_text=context.messages[-1].content if context.messages else "",
            messages=messages,
            working_memory=evolution.outcome.working_memory,
            session_memory=evolution.outcome.session_memory,
            summary=snapshot.summary,
            intents=intents,
            requested_attributes=(
                list(semantic_result.requested_attributes)
                if semantic_result is not None
                else []
            ),
            trip=trip_context,
            knowledge_items=list(knowledge_items),
        )
        return build_context(request)

    def tool_executions(self, run_id: uuid.UUID) -> list[TaskExecutionRecord]:
        """只读返回本执行脱敏工具轨迹（与 SSE 任务事件同源）。"""
        return list_tool_executions(self.database, run_id)

    def execution_trace(self, run_id: uuid.UUID) -> RunExecutionTrace | None:
        """只读返回同一执行的可核对轨迹：run 实际用量与各任务脱敏记录。"""
        record = repository.get_run_record(self.database, run_id)
        if record is None:
            return None
        tasks = tuple(list_tool_executions(self.database, run_id))
        return RunExecutionTrace(
            run_id=run_id,
            token_usage=record.token_usage,
            tasks=tasks,
        )

    def set_model(self, model: ChatModel) -> None:
        self._model = model

    def set_semantic_service(self, semantic_service: SemanticService | None) -> None:
        self._semantic_service = semantic_service

    def set_tool_registry(self, tool_registry: ToolRegistry) -> None:
        self._tool_registry = tool_registry
        self._tool_scheduler = ToolScheduler(
            self.database,
            tool_registry,
            max_read_concurrency=self._max_read_concurrency,
        )

    def set_tool_planner(self, tool_planner: TaskPlanner | None) -> None:
        self._tool_planner = tool_planner or DeterministicToolPlanner()

    async def _parse_semantics(
        self,
        run_id: uuid.UUID,
        context: repository.RunContext,
        state: RunState,
    ) -> SemanticStageOutcome:
        """兼容包装：语义解析调用已拆分至 semantic_stage 模块。"""
        return await execute_semantic_stage(self._semantic_service, run_id, context, state)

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
        return subscribe_run(self._states, self.database, run_id, after_sequence)

    def unsubscribe(self, run_id: uuid.UUID, subscription: Subscription) -> None:
        unsubscribe_run(self._states, run_id, subscription)

    async def cancel(self, run_id: uuid.UUID) -> str | None:
        return await cancel_run(
            self.database, self._states, self.cancel_grace_seconds, run_id
        )

    async def shutdown(self) -> None:
        self._shutting_down = True
        await shutdown_runs(self._states)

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
        self,
        run_id: uuid.UUID,
        content: str,
        token_usage: dict[str, object] | None,
        semantic_result: ParseResult | None = None,
    ) -> None:
        self._emit(run_id, "task.cancelled", task_payload())
        assistant_id = await self._persist_and_complete(
            run_id, content, status="CANCELLED", semantic_result=semantic_result
        )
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
        semantic_result: ParseResult | None = None
        summary_update: str | None = None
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
            self._emit(run_id, "task.started", task_payload())
            cancelled = False
            failure: ErrorInfo | None = None

            if state.cancel_event.is_set():
                cancelled = True
            else:
                stage = await self._parse_semantics(run_id, context, state)
                semantic_suffix = stage.suffix
                semantic_result = stage.result
                if semantic_result is not None:
                    self._semantic_results[run_id] = semantic_result
                if stage.cancelled or state.cancel_event.is_set():
                    cancelled = True
                else:
                    tool_stage = await execute_tool_stage(
                        database=self.database,
                        registry=self._tool_registry,
                        planner=self._tool_planner,
                        scheduler=self._tool_scheduler,
                        run_id=run_id,
                        context=context,
                        parse_result=semantic_result,
                        emit=lambda event_type, payload: self._emit(
                            run_id, event_type, payload
                        ),
                        cancel_event=state.cancel_event,
                    )
                    if tool_stage.cancelled or state.cancel_event.is_set():
                        cancelled = True
                    else:
                        bundle = self._build_context_bundle(
                            context, semantic_result, tool_stage.knowledge_items
                        )
                        if bundle.summary_updated:
                            summary_update = bundle.summary
                        context_prefix = render_context_sections(bundle)
                        messages = [
                            ChatMessage(
                                role="system",
                                content=(
                                    SYSTEM_INSTRUCTION
                                    + "\n\n"
                                    + context_prefix
                                    + tool_stage.context_text
                                    + semantic_suffix
                                ),
                            ),
                            *[
                                ChatMessage(role=item.role, content=item.content)
                                for item in bundle.messages
                            ],
                        ]
                        outcome = StreamOutcome()
                        try:
                            await consume_answer_stream(
                                self._model,
                                messages,
                                run_id=run_id,
                                cancel_event=state.cancel_event,
                                emit_delta=lambda text: self._emit(
                                    run_id,
                                    "message.delta",
                                    {
                                        "message_id": str(assistant_message_id),
                                        "text": text,
                                    },
                                ),
                                outcome=outcome,
                            )
                        finally:
                            accumulated = outcome.accumulated
                            model_name = outcome.model_name
                            usage = outcome.usage
                        if outcome.cancelled:
                            cancelled = True
                        failure = outcome.failure

            if state.cancel_event.is_set() and failure is None:
                cancelled = True
            content = "".join(accumulated)
            token_usage = token_usage_payload(usage, model_name)

            if cancelled:
                await self._finish_cancelled(
                    run_id, content, token_usage, semantic_result=semantic_result
                )
            elif failure is not None:
                logger.warning(
                    "模型执行失败 run_id=%s code=%s",
                    run_id,
                    failure.code,
                )
                failed_payload = {**task_payload(), "error": failure.to_payload()}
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
                self._emit(run_id, "task.completed", task_payload())
                assistant_final_id = await self._persist_and_complete(
                    run_id,
                    content,
                    status="COMPLETED",
                    semantic_result=semantic_result,
                    summary_update=summary_update,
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
                        token_usage_payload(usage, model_name),
                        semantic_result=semantic_result,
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
        self,
        run_id: uuid.UUID,
        content: str,
        *,
        status: str,
        semantic_result: ParseResult | None = None,
        summary_update: str | None = None,
    ) -> str | None:
        if not content.strip():
            return None
        snapshot: dict[str, object] | None = None
        if semantic_result is not None and status in {"COMPLETED", "CANCELLED"}:
            snapshot = semantic_focus_snapshot(
                run_id, repository.assistant_message_id(run_id), semantic_result
            )
        persisted_id = repository.persist_assistant_message(
            self.database,
            run_id,
            content=content,
            status=status,
            citations=[],
            semantic_snapshot=snapshot,
            parse_result=semantic_result,
            track_state=status == "COMPLETED",
            summary_update=summary_update if status == "COMPLETED" else None,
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
