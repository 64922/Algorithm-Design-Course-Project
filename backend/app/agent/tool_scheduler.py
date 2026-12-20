"""基于 graphlib 拓扑校验与 asyncio 的统一工具调度器。

独立只读任务限量并发，写任务串行；前置失败只跳过依赖项；取消后不再派发，
在途工具晚到结果无权写入轨迹或事件。工具调用通过 ``asyncio.to_thread``
移出事件循环，轨迹与事件来自同一任务执行结果结构。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.errors import ErrorInfo, error_for
from app.agent.execution_store import (
    RedactedSummary,
    finish_task_execution,
    record_terminal_task_execution,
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
from app.agent.tool_registry import AgentContext, ToolMode, ToolRegistry, ToolSpec
from app.database.session import Database

EmitCallback = Callable[[str, dict[str, Any]], object]


@dataclass(frozen=True)
class TaskExecutionOutcome:
    task: TaskDefinition
    status: str
    duration_ms: float | None = None
    result: BaseModel | None = None
    error: ErrorInfo | None = None
    blocked_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolExecutionOutcome:
    outcomes: tuple[TaskExecutionOutcome, ...]
    cancelled: bool = False


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):
        return


def _release(permit: Any) -> None:
    try:
        permit.release()
    except Exception:
        return


def _base_payload(task: TaskDefinition, spec: ToolSpec) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "tool": spec.name,
        "display_text": spec.display_text,
        "depends_on": list(task.depends_on),
    }


def _error_from_tool(output: BaseModel) -> ErrorInfo:
    raw = getattr(output, "error", None)
    if raw is not None:
        code = getattr(raw, "code", None)
        message = getattr(raw, "message", None)
        retryable = getattr(raw, "retryable", None)
        if isinstance(code, str) and isinstance(message, str):
            return ErrorInfo(
                code=code,
                message=message,
                retryable=bool(retryable) if isinstance(retryable, bool) else False,
            )
    return error_for("TOOL_EXECUTION_FAILED")


def _status_value(output: BaseModel) -> str:
    raw = getattr(output, "status", None)
    value = getattr(raw, "value", raw)
    return str(value) if value is not None else "FAILED"


def _item_count(output: BaseModel) -> int | None:
    data = getattr(output, "data", None)
    if data is None:
        return None
    items = getattr(data, "items", None)
    if isinstance(items, list):
        return len(items)
    feasible = getattr(data, "feasible", None)
    if isinstance(feasible, list):
        return len(feasible)
    return None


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
        for task in ordered:
            spec = self._registry.spec(task.tool)
            assert spec is not None and spec.handler is not None
            specs[task.task_id] = spec

        pending: dict[str, TaskDefinition] = {task.task_id: task for task in ordered}
        order = [task.task_id for task in ordered]
        success_outputs: dict[str, BaseModel] = {}
        outcomes: dict[str, TaskExecutionOutcome] = {}
        blocked: set[str] = set()
        produced: set[uuid.UUID] = set()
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
                        self._emit_skipped(
                            run_id, task, spec, blocked_deps, emit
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
                            frozenset(produced),
                        )
                    except TaskGraphError as error:
                        self._emit_failed_before_dispatch(
                            run_id, task, spec, error, emit
                        )
                        outcomes[task_id] = TaskExecutionOutcome(
                            task=task, status="FAILED", error=_error_from_graph(error)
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
                    if pending:
                        # 理论上拓扑顺序下不会留下无法就绪的任务；保守地停止派发。
                        break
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
                    except Exception:
                        outcome = TaskExecutionOutcome(
                            task=pending.get(task_id, ordered[order.index(task_id)]),
                            status="FAILED",
                            error=error_for("TOOL_EXECUTION_FAILED"),
                        )
                    if outcome is None:
                        continue
                    outcomes[task_id] = outcome
                    if outcome.status == "COMPLETED" and outcome.result is not None:
                        success_outputs[task_id] = outcome.result
                        produced.update(extract_produced_ids(outcome.result))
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
        produced: frozenset[uuid.UUID],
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

    def _emit_skipped(
        self,
        run_id: uuid.UUID,
        task: TaskDefinition,
        spec: ToolSpec,
        blocked_by: tuple[str, ...],
        emit: EmitCallback,
    ) -> None:
        error = error_for("DEPENDENCY_FAILED")
        payload = {
            **_base_payload(task, spec),
            "blocked_by": list(blocked_by),
            "error": error.to_payload(),
        }
        emit("task.skipped", payload)
        summary = RedactedSummary(
            status="SKIPPED",
            error_code=error.code,
            blocked_by=list(blocked_by),
        )
        record_terminal_task_execution(
            self._database, run_id, task=task, summary=summary
        )

    def _emit_failed_before_dispatch(
        self,
        run_id: uuid.UUID,
        task: TaskDefinition,
        spec: ToolSpec,
        error: TaskGraphError,
        emit: EmitCallback,
    ) -> None:
        payload = {
            **_base_payload(task, spec),
            "error": error.to_error_payload(),
        }
        emit("task.failed", payload)
        summary = RedactedSummary(status="FAILED", error_code=error.code)
        record_terminal_task_execution(
            self._database, run_id, task=task, summary=summary
        )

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
                    _release(permit)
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
            base = _base_payload(task, spec)
            started_at = time.perf_counter()
            emit("task.started", base)
            start_task_execution(self._database, run_id, task)
            inner: asyncio.Task[BaseModel] = asyncio.create_task(
                asyncio.to_thread(spec.handler, payload_input, context)
            )
            cancel_wait = asyncio.create_task(cancel_event.wait())
            done, _pending = await asyncio.wait(
                {inner, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
            )

            if cancel_wait in done and cancel_wait.result():
                inner.cancel()
                inner.add_done_callback(_consume_task_result)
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
            output: BaseModel | None
            try:
                output = inner.result()
            except Exception:
                output = None
            duration_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
            if not isinstance(output, BaseModel):
                error = error_for("TOOL_EXECUTION_FAILED")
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
                        error_code=error.code,
                    ),
                )
                return TaskExecutionOutcome(
                    task=task, status="FAILED", duration_ms=duration_ms, error=error
                )

            result_status = _status_value(output)
            degraded = bool(getattr(output, "degraded", False))
            missing = getattr(output, "missing_fields", None)
            missing_fields = (
                [str(item) for item in missing] if isinstance(missing, list) else []
            )
            if result_status in {"FAILED", "UNAVAILABLE", "CONFLICT"}:
                error = _error_from_tool(output)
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
                    item_count=_item_count(output),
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
            _release(permit)


def _error_from_graph(error: TaskGraphError) -> ErrorInfo:
    info = error_for(error.code)
    return ErrorInfo(
        code=error.code,
        message=error.message or info.message,
        retryable=info.retryable,
    )


__all__ = ["TaskExecutionOutcome", "ToolExecutionOutcome", "ToolScheduler"]
