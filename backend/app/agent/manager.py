from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.agent import repository
from app.agent.answer_stage import is_pure_knowledge_turn, run_answer_stage
from app.agent.context_stage import build_context_bundle
from app.agent.errors import ErrorInfo, error_for
from app.agent.events import RunEvent, make_event
from app.agent.execution_store import (
    RunExecutionTrace,
    TaskExecutionRecord,
    list_tool_executions,
)
from app.agent.knowledge_stage import provided_from_knowledge_items
from app.agent.manager_lifecycle import (
    cancel_run,
    shutdown_runs,
    subscribe_run,
    unsubscribe_run,
)
from app.agent.manager_persist import finish_cancelled, persist_and_complete
from app.agent.model import SYSTEM_INSTRUCTION, ChatMessage, ChatModel, TokenUsage
from app.agent.semantic_stage import (
    SemanticStageOutcome,
    execute_semantic_stage,
)
from app.agent.state import RunGone, RunState, Subscription
from app.agent.streaming import (
    StreamOutcome,
    task_payload,
    token_usage_payload,
)
from app.agent.tool_planner import DeterministicToolPlanner, TaskPlanner
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_stage import execute_tool_stage
from app.agent.tool_state_records import ToolStateRecords
from app.conversation.context_builder import render_context_sections
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService
from app.rag.qa_contracts import MAX_PROVIDED_EVIDENCE
from app.rag.qa_prompt import render_knowledge_instruction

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

    async def _execute(self, run_id: uuid.UUID) -> None:
        state = self._state(run_id)
        assistant_message_id = repository.assistant_message_id(run_id)
        accumulated: list[str] = []
        model_name: str | None = None
        usage: TokenUsage | None = None
        semantic_result: ParseResult | None = None
        summary_update: str | None = None
        summary_cursor: int | None = None
        tool_records: ToolStateRecords | None = None
        strict_content: str | None = None
        citations: list[object] = []
        knowledge_snapshot: dict[str, Any] | None = None
        stream_outcome: StreamOutcome | None = None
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
                        if (
                            tool_stage.display_collections
                            or tool_stage.pending_operations
                            or tool_stage.canvas is not None
                            or tool_stage.focus_updates
                        ):
                            tool_records = ToolStateRecords(
                                display_collections=tool_stage.display_collections,
                                pending_operations=tool_stage.pending_operations,
                                canvas=tool_stage.canvas,
                                focus_updates=tool_stage.focus_updates,
                            )
                        if tool_stage.canvas is not None:
                            canvas = tool_stage.canvas
                            self._emit(
                                run_id,
                                "canvas.updated",
                                {
                                    "plan_id": str(canvas.plan_id),
                                    "revision": canvas.revision,
                                    "canvas": canvas.model_dump(mode="json"),
                                },
                            )
                        qa_context = tool_stage.knowledge_qa
                        bundle = build_context_bundle(
                            self.database,
                            context,
                            semantic_result,
                            tool_stage.knowledge_items,
                            tool_records=tool_records,
                            knowledge_instruction=(
                                render_knowledge_instruction(qa_context.resolution)
                                if qa_context is not None
                                else ""
                            ),
                            max_knowledge_items=(
                                MAX_PROVIDED_EVIDENCE
                                if qa_context is not None
                                else None
                            ),
                        )
                        if bundle.summary_updated:
                            summary_update = bundle.summary
                        summary_cursor = bundle.summary_cursor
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
                        strict_context = (
                            qa_context
                            if is_pure_knowledge_turn(
                                qa_context,
                                knowledge_only=tool_stage.knowledge_only,
                            )
                            else None
                        )
                        provided = (
                            provided_from_knowledge_items(
                                bundle.knowledge_items, strict_context
                            )
                            if strict_context is not None
                            else []
                        )
                        stream_outcome = StreamOutcome()
                        stage_result = await run_answer_stage(
                            model=self._model,
                            messages=messages,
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
                            strict_context=strict_context,
                            provided=provided,
                            outcome=stream_outcome,
                        )
                        accumulated = stage_result.accumulated
                        model_name = stage_result.model_name
                        usage = stage_result.usage
                        if stage_result.cancelled:
                            cancelled = True
                        failure = stage_result.failure
                        strict_content = stage_result.final_content
                        citations = list(stage_result.citations)
                        knowledge_snapshot = stage_result.knowledge_snapshot

            if state.cancel_event.is_set() and failure is None:
                cancelled = True
            content = (
                strict_content
                if strict_content is not None
                else "".join(accumulated)
            )
            token_usage = token_usage_payload(usage, model_name)

            if cancelled:
                await finish_cancelled(
                    self,
                    run_id,
                    content,
                    token_usage,
                    semantic_result=semantic_result,
                    citations=citations if strict_content is not None else None,
                )
            elif failure is not None:
                logger.warning(
                    "模型执行失败 run_id=%s code=%s",
                    run_id,
                    failure.code,
                )
                failed_payload = {**task_payload(), "error": failure.to_payload()}
                self._emit(run_id, "task.failed", failed_payload)
                assistant_final_id = await persist_and_complete(
                    self,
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
                assistant_final_id = await persist_and_complete(
                    self,
                    run_id,
                    content,
                    status="COMPLETED",
                    semantic_result=semantic_result,
                    summary_update=summary_update,
                    tool_records=tool_records,
                    summary_cursor=summary_cursor,
                    citations=citations,
                    knowledge_snapshot=knowledge_snapshot,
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
                    cancel_text = (
                        "".join(stream_outcome.accumulated)
                        if stream_outcome is not None
                        else "".join(accumulated)
                    )
                    await finish_cancelled(
                        self,
                        run_id,
                        cancel_text,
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
