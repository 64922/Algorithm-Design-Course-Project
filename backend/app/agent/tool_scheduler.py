"""基于 graphlib 拓扑校验与 asyncio 的统一工具调度器。

独立只读任务限量并发，写任务串行；前置失败只跳过依赖项；取消后不再派发，
在途工具晚到结果无权写入轨迹或事件。工具调用通过 ``asyncio.to_thread``
移出事件循环，轨迹与事件来自同一任务执行结果结构。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.errors import ErrorInfo, error_for
from app.agent.execution_store import (
    RedactedSummary,
    finish_task_execution,
    start_task_execution,
)
from app.agent.task_graph import (
    TaskDefinition,
    TaskGraph,
    TaskGraphError,
    bind_task_params,
    extract_produced_ids,
    validate_scope_for_params,
    validate_task_graph,
)
from app.agent.tool_outcome import (
    EmitCallback,
    TaskExecutionOutcome,
    ToolExecutionOutcome,
    base_payload,
    consume_task_result,
    emit_failed_before_dispatch,
    emit_skipped,
    emit_unexpected_failure,
    error_from_graph,
    error_from_tool,
    item_count,
    log_task_failure,
    release,
    status_value,
)
from app.agent.tool_registry import AgentContext, ToolMode, ToolRegistry, ToolSpec
from app.database.session import Database
from app.tool_contract import ToolResult


class ToolScheduler:
    def __init__(
        self,
        database: Database,
        registry: ToolRegistry,
        *,
        max_read_concurrency: int = 4,
    ) -> None:
        if max_read_concurrency < 1:
            raise ValueError("只读工具并发上限必须大于 0")
        self._database = database
        self._registry = registry
        self._max_read_concurrency = max_read_concurrency

    async def execute(
        self,
        run_id: uuid.UUID,
        graph: TaskGraph,
        context: AgentContext,
        *,
        emit: EmitCallback,
        cancel_event: asyncio.Event,
    ) -> ToolExecutionOutcome:
        ordered = validate_task_graph(graph, self._registry, context)
        if not ordered:
            return ToolExecutionOutcome(outcomes=(), cancelled=cancel_event.is_set())
        specs: dict[str, ToolSpec] = {}
        by_id: dict[str, TaskDefinition] = {}
        for task in ordered:
            spec = self._registry.spec(task.tool)
            assert spec is not None and spec.handler is not None
            specs[task.task_id] = spec
            by_id[task.task_id] = task

        pending: dict[str, TaskDefinition] = {task.task_id: task for task in ordered}
        order = [task.task_id for task in ordered]
        success_outputs: dict[str, BaseModel] = {}
        outcomes: dict[str, TaskExecutionOutcome] = {}
        blocked: set[str] = set()
        produced: dict[str, set[uuid.UUID]] = {}
        running: dict[asyncio.Task[TaskExecutionOutcome | None], str] = {}
        read_semaphore = asyncio.Semaphore(self._max_read_concurrency)
        write_lock = asyncio.Lock()
        cancelled = False

        try:
            while pending or running:
                if cancel_event.is_set():
                    cancelled = True
                    if running:
                        settled = await asyncio.gather(
                            *running.keys(), return_exceptions=True
                        )
                        for task_obj, result in zip(running.keys(), settled, strict=True):
                            task_id = running[task_obj]
                            if isinstance(result, TaskExecutionOutcome):
                                outcomes[task_id] = result
                    running.clear()
                    break

                # 按拓扑顺序处理已就绪任务：绑定、校验、启动或跳过。
                for task_id in [item for item in order if item in pending]:
                    if cancel_event.is_set():
                        break
                    task = pending[task_id]
                    spec = specs[task_id]
                    blocked_deps = tuple(dep for dep in task.depends_on if dep in blocked)
                    if blocked_deps:
                        emit_skipped(
                            self._database,
                            run_id,
                            task,
                            spec,
                            blocked_deps,
                            emit,
                        )
                        outcomes[task_id] = TaskExecutionOutcome(
                            task=task,
                            status="SKIPPED",
                            error=error_for("DEPENDENCY_FAILED"),
                            blocked_by=blocked_deps,
                        )
                        blocked.add(task_id)
                        del pending[task_id]
                        continue
                    if not all(dep in success_outputs for dep in task.depends_on):
                        continue
                    try:
                        bound = self._bind_and_validate(
                            task,
                            spec,
                            success_outputs,
                            context,
                            {
                                kind: frozenset(ids)
                                for kind, ids in produced.items()
                            },
                        )
                    except TaskGraphError as error:
                        emit_failed_before_dispatch(
                            self._database,
                            run_id,
                            task,
                            spec,
                            error,
                            emit,
                        )
                        outcomes[task_id] = TaskExecutionOutcome(
                            task=task, status="FAILED", error=error_from_graph(error)
                        )
                        blocked.add(task_id)
                        del pending[task_id]
                        continue
                    del pending[task_id]
                    running_task = asyncio.create_task(
                        self._run_task(
                            run_id,
                            task,
                            spec,
                            bound,
                            context,
                            emit=emit,
                            cancel_event=cancel_event,
                            read_semaphore=read_semaphore,
                            write_lock=write_lock,
                        )
                    )
                    running[running_task] = task_id

                if cancel_event.is_set():
                    continue
                if not running:
                    break
                cancel_wait = asyncio.create_task(cancel_event.wait())
                done, _pending = await asyncio.wait(
                    {*running.keys(), cancel_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                cancel_wait.cancel()
                await asyncio.gather(cancel_wait, return_exceptions=True)
                for task_obj in [item for item in running if item in done]:
                    task_id = running.pop(task_obj)
                    try:
                        outcome = task_obj.result()
                    except Exception as exc:
                        error_type = type(exc).__name__
                        task = by_id[task_id]
                        spec = specs[task_id]
                        log_task_failure(run_id, task_id, spec.name, error_type)
                        failure = error_for("TOOL_EXECUTION_FAILED")
                        emit_unexpected_failure(
                            self._database,
                            run_id,
                            task,
                            spec,
                            failure,
                            error_type,
                            emit,
                        )
                        outcomes[task_id] = TaskExecutionOutcome(
                            task=task,
                            status="FAILED",
                            error=failure,
                            error_type=error_type,
                        )
                        blocked.add(task_id)
                        continue
                    if outcome is None:
                        continue
                    outcomes[task_id] = outcome
                    if outcome.status == "COMPLETED" and outcome.result is not None:
                        success_outputs[task_id] = outcome.result
                        for kind, ids in extract_produced_ids(outcome.result).items():
                            if ids:
                                produced.setdefault(kind, set()).update(ids)
                    else:
                        blocked.add(task_id)
        finally:
            leftover = [item for item in running if not item.done()]
            for pending_obj in leftover:
                pending_obj.cancel()
            if leftover:
                await asyncio.gather(*leftover, return_exceptions=True)

        ordered_outcomes = tuple(
            outcomes[task_id] for task_id in order if task_id in outcomes
        )
        if any(item.status == "CANCELLED" for item in ordered_outcomes):
            cancelled = True
        return ToolExecutionOutcome(outcomes=ordered_outcomes, cancelled=cancelled)

    def _bind_and_validate(
        self,
        task: TaskDefinition,
        spec: ToolSpec,
        outputs: Mapping[str, BaseModel],
        context: AgentContext,
        produced: Mapping[str, frozenset[uuid.UUID]],
    ) -> BaseModel:
        bound = bind_task_params(task.params, task_id=task.task_id, outputs=outputs)
        try:
            validated = spec.input_model.model_validate(bound)
        except ValidationError as error:
            raise TaskGraphError(
                "INVALID_PARAMS",
                f"依赖绑定后的参数校验失败（任务：{task.task_id}）",
                task_id=task.task_id,
            ) from error
        validate_scope_for_params(
            validated.model_dump(mode="json"),
            context=context,
            produced=produced,
            task_id=task.task_id,
        )
        return validated

    async def _acquire(self, permit: Any, cancel_event: asyncio.Event) -> bool:
        acquire_task: asyncio.Task[Any] = asyncio.create_task(permit.acquire())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {acquire_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if (
                acquire_task in done
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
                and bool(acquire_task.result())
            ):
                cancel_task.cancel()
                await asyncio.gather(cancel_task, return_exceptions=True)
                if cancel_event.is_set():
                    release(permit)
                    return False
                return True
            acquire_task.cancel()
            cancel_task.cancel()
            await asyncio.gather(acquire_task, cancel_task, return_exceptions=True)
            return False
        except asyncio.CancelledError:
            acquire_task.cancel()
            cancel_task.cancel()
            await asyncio.gather(acquire_task, cancel_task, return_exceptions=True)
            raise

    async def _run_task(
        self,
        run_id: uuid.UUID,
        task: TaskDefinition,
        spec: ToolSpec,
        payload_input: BaseModel,
        context: AgentContext,
        *,
        emit: EmitCallback,
        cancel_event: asyncio.Event,
        read_semaphore: asyncio.Semaphore,
        write_lock: asyncio.Lock,
    ) -> TaskExecutionOutcome | None:
        assert spec.handler is not None
        permit: Any = write_lock if spec.mode is ToolMode.WRITE else read_semaphore
        if not await self._acquire(permit, cancel_event):
            return None
        try:
            if cancel_event.is_set():
                return None
            base = base_payload(task, spec)
            started_at = time.perf_counter()
            if not start_task_execution(self._database, run_id, task):
                duration_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
                log_task_failure(
                    run_id, task.task_id, spec.name, "DuplicateTaskExecution"
                )
                error = ErrorInfo(
                    code="TOOL_EXECUTION_FAILED",
                    message="任务执行记录冲突，已拒绝重复执行",
                    retryable=False,
                )
                emit(
                    "task.failed",
                    {
                        **base,
                        "duration_ms": duration_ms,
                        "error": error.to_payload(),
                        "error_type": "DuplicateTaskExecution",
                    },
                )
                return TaskExecutionOutcome(
                    task=task,
                    status="FAILED",
                    duration_ms=duration_ms,
                    error=error,
                    error_type="DuplicateTaskExecution",
                )
            emit("task.started", base)
            inner: asyncio.Task[BaseModel] = asyncio.create_task(
                asyncio.to_thread(spec.handler, payload_input, context)
            )
            cancel_wait = asyncio.create_task(cancel_event.wait())
            done, _pending = await asyncio.wait(
                {inner, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
            )

            if cancel_wait in done and cancel_wait.result():
                inner.cancel()
                inner.add_done_callback(consume_task_result)
                await asyncio.gather(inner, return_exceptions=True)
                duration_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
                emit("task.cancelled", {**base, "duration_ms": duration_ms})
                finish_task_execution(
                    self._database,
                    run_id,
                    task.task_id,
                    RedactedSummary(status="CANCELLED", duration_ms=duration_ms),
                )
                return TaskExecutionOutcome(
                    task=task, status="CANCELLED", duration_ms=duration_ms
                )

            cancel_wait.cancel()
            await asyncio.gather(cancel_wait, return_exceptions=True)
            output: object
            error_type: str | None = None
            try:
                output = inner.result()
            except Exception as exc:
                output = None
                error_type = type(exc).__name__
                log_task_failure(run_id, task.task_id, spec.name, error_type)
            duration_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            if not isinstance(output, ToolResult):
                error = error_for("TOOL_EXECUTION_FAILED")
                resolved_error_type = error_type or "INVALID_OUTPUT"
                emit(
                    "task.failed",
                    {
                        **base,
                        "duration_ms": duration_ms,
                        "error": error.to_payload(),
                        "error_type": resolved_error_type,
                    },
                )
                finish_task_execution(
                    self._database,
                    run_id,
                    task.task_id,
                    RedactedSummary(
                        status="FAILED",
                        duration_ms=duration_ms,
                        error_code=error.code,
                        error_type=resolved_error_type,
                    ),
                )
                return TaskExecutionOutcome(
                    task=task,
                    status="FAILED",
                    duration_ms=duration_ms,
                    error=error,
                    error_type=resolved_error_type,
                )

            result_status = status_value(output)
            degraded = bool(output.degraded)
            missing_fields = [str(item) for item in output.missing_fields]
            if result_status in {"FAILED", "UNAVAILABLE", "CONFLICT"}:
                error = error_from_tool(output)
                emit(
                    "task.failed",
                    {**base, "duration_ms": duration_ms, "error": error.to_payload()},
                )
                finish_task_execution(
                    self._database,
                    run_id,
                    task.task_id,
                    RedactedSummary(
                        status="FAILED",
                        duration_ms=duration_ms,
                        result_status=result_status,
                        error_code=error.code,
                        degraded=degraded,
                        missing_fields=missing_fields,
                    ),
                )
                return TaskExecutionOutcome(
                    task=task, status="FAILED", duration_ms=duration_ms, error=error
                )

            emit("task.completed", {**base, "duration_ms": duration_ms})
            finish_task_execution(
                self._database,
                run_id,
                task.task_id,
                RedactedSummary(
                    status="COMPLETED",
                    duration_ms=duration_ms,
                    result_status=result_status,
                    item_count=item_count(output),
                    degraded=degraded,
                    missing_fields=missing_fields,
                ),
            )
            return TaskExecutionOutcome(
                task=task,
                status="COMPLETED",
                duration_ms=duration_ms,
                result=output,
            )
        finally:
            release(permit)


__all__ = [
    "EmitCallback",
    "TaskExecutionOutcome",
    "ToolExecutionOutcome",
    "ToolScheduler",
]
