"""任务图定义、静态校验、依赖输出绑定与对象/版本上下文校验。"""

from __future__ import annotations

import graphlib
import re
import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.agent.errors import error_for
from app.agent.tool_registry import AgentContext, ToolRegistry, ToolSpec

_TASK_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"
_REFERENCE_PATTERN = re.compile(
    r"^\$\{outputs\.([A-Za-z][A-Za-z0-9_-]{0,63})\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)\}$"
)

_FORBIDDEN_CONTEXT_KEYS = frozenset(
    {
        "conversation_id",
        "session_id",
        "run_id",
        "execution_id",
        "user_id",
        "owner_id",
        "authorization",
        "authorized",
        "confirmation",
        "confirmed",
        "source_authorization",
        "data_source",
        "pending_operation_id",
    }
)
_FORBIDDEN_TOP_LEVEL_KEYS = _FORBIDDEN_CONTEXT_KEYS | {"source", "tool"}

_OBJECT_KEYS: dict[str, str] = {
    "trip_id": "trip",
    "order_id": "order",
    "candidate_id": "candidate",
    "option_id": "option",
    "ticket_id": "ticket",
}
_OBJECT_LIST_KEYS: dict[str, str] = {
    "ticket_ids": "ticket",
    "passenger_ids": "passenger",
}
_ID_KEYS = frozenset(set(_OBJECT_KEYS) | set(_OBJECT_LIST_KEYS) | {"id"})


class TaskGraphError(Exception):
    def __init__(
        self, code: str, message: str | None = None, *, task_id: str | None = None
    ) -> None:
        info = error_for(code)
        self.code = code
        self.message = message or info.message
        self.task_id = task_id
        super().__init__(f"{self.code}: {self.message}")

    def to_error_payload(self) -> dict[str, object]:
        info = error_for(self.code)
        return {
            "code": self.code,
            "message": self.message or info.message,
            "retryable": info.retryable,
        }


class TaskDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(pattern=_TASK_ID_PATTERN)
    tool: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("depends_on")
    @classmethod
    def _unique_dependencies(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("依赖列表不能包含重复任务 ID")
        return value


class TaskGraph(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[TaskDefinition] = Field(default_factory=list)


def _invalid_task(task_id: str, message: str) -> TaskGraphError:
    return TaskGraphError("INVALID_PARAMS", message, task_id=task_id)


def _scan_forbidden(value: object, *, task_id: str, top_level: bool) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TaskGraphError("INVALID_PARAMS", "参数键必须是文本", task_id=task_id)
            if key in _FORBIDDEN_CONTEXT_KEYS or (
                top_level and key in _FORBIDDEN_TOP_LEVEL_KEYS
            ):
                raise TaskGraphError(
                    "FORBIDDEN_CONTEXT_PARAMETER",
                    info_message("FORBIDDEN_CONTEXT_PARAMETER"),
                    task_id=task_id,
                )
            _scan_forbidden(item, task_id=task_id, top_level=False)
    elif isinstance(value, list):
        for item in value:
            _scan_forbidden(item, task_id=task_id, top_level=False)


def info_message(code: str) -> str:
    return error_for(code).message


def _scan_references(
    value: object,
    *,
    task: TaskDefinition,
    known_ids: set[str],
) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and "${" in key:
                raise TaskGraphError(
                    "INVALID_REFERENCE", info_message("INVALID_REFERENCE"), task_id=task.task_id
                )
            refs.extend(_scan_references(item, task=task, known_ids=known_ids))
    elif isinstance(value, list):
        for item in value:
            refs.extend(_scan_references(item, task=task, known_ids=known_ids))
    elif isinstance(value, str) and "${" in value:
        match = _REFERENCE_PATTERN.match(value)
        if match is None:
            raise TaskGraphError(
                "INVALID_REFERENCE", info_message("INVALID_REFERENCE"), task_id=task.task_id
            )
        source_task, path = match.groups()
        if source_task not in known_ids:
            raise TaskGraphError(
                "MISSING_DEPENDENCY", info_message("MISSING_DEPENDENCY"), task_id=task.task_id
            )
        if source_task not in task.depends_on:
            raise TaskGraphError(
                "UNDECLARED_DEPENDENCY",
                info_message("UNDECLARED_DEPENDENCY"),
                task_id=task.task_id,
            )
        refs.append((source_task, path))
    return refs


def _validation_fields(error: ValidationError) -> str:
    locations: list[str] = []
    for detail in error.errors():
        loc = ".".join(str(part) for part in detail.get("loc", ()))
        if loc and loc not in locations:
            locations.append(loc[:64])
    return "、".join(locations[:4]) or "未知字段"


def _validate_model(
    spec: ToolSpec,
    params: Mapping[str, Any],
    *,
    task_id: str,
) -> BaseModel:
    try:
        return spec.input_model.model_validate(params)
    except ValidationError as error:
        raise TaskGraphError(
            "INVALID_PARAMS",
            f"工具参数校验失败（字段：{_validation_fields(error)}）",
            task_id=task_id,
        ) from error


def _parse_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


def _allowed_for(
    kind: str, context: AgentContext, produced: frozenset[uuid.UUID]
) -> frozenset[uuid.UUID]:
    base = {
        "trip": context.allowed_trip_ids,
        "order": context.allowed_order_ids,
        "ticket": context.allowed_ticket_ids,
        "candidate": context.allowed_candidate_ids,
        "option": context.allowed_option_ids,
        "passenger": context.allowed_passenger_ids,
    }[kind]
    return frozenset(base) | produced


def _validate_object_value(
    value: object,
    *,
    kind: str,
    context: AgentContext,
    produced: frozenset[uuid.UUID],
    task_id: str,
) -> None:
    allowed = _allowed_for(kind, context, produced)
    if isinstance(value, list):
        items: list[object] = list(value)
    else:
        items = [value]
    for item in items:
        if item is None:
            continue
        parsed = _parse_uuid(item)
        if parsed is None or parsed not in allowed:
            raise TaskGraphError(
                "UNAUTHORIZED_OBJECT", info_message("UNAUTHORIZED_OBJECT"), task_id=task_id
            )


def _scan_scope_objects(
    value: object,
    *,
    context: AgentContext,
    produced: frozenset[uuid.UUID],
    task_id: str,
) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _OBJECT_KEYS:
                _validate_object_value(
                    item,
                    kind=_OBJECT_KEYS[key],
                    context=context,
                    produced=produced,
                    task_id=task_id,
                )
            elif key in _OBJECT_LIST_KEYS:
                _validate_object_value(
                    item,
                    kind=_OBJECT_LIST_KEYS[key],
                    context=context,
                    produced=produced,
                    task_id=task_id,
                )
            else:
                _scan_scope_objects(item, context=context, produced=produced, task_id=task_id)
    elif isinstance(value, list):
        for item in value:
            _scan_scope_objects(item, context=context, produced=produced, task_id=task_id)


def validate_scope_for_params(
    params: Mapping[str, Any],
    *,
    context: AgentContext,
    produced: frozenset[uuid.UUID] = frozenset(),
    task_id: str,
) -> None:
    _scan_scope_objects(params, context=context, produced=produced, task_id=task_id)
    if "revision" not in params or params["revision"] is None:
        return
    revision = params["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise TaskGraphError("INVALID_PARAMS", "revision 必须是整数", task_id=task_id)
    expected = context.state_revision
    trip_id = _parse_uuid(params.get("trip_id"))
    if trip_id is not None and trip_id in context.trip_revisions:
        expected = context.trip_revisions[trip_id]
    if revision != expected:
        raise TaskGraphError(
            "REVISION_CONFLICT", info_message("REVISION_CONFLICT"), task_id=task_id
        )


def validate_task_graph(
    graph: TaskGraph,
    registry: ToolRegistry,
    context: AgentContext,
    *,
    produced: frozenset[uuid.UUID] = frozenset(),
) -> tuple[TaskDefinition, ...]:
    """全量静态校验；返回拓扑顺序任务。任何结构错误在任何派发前拒绝。"""

    seen: set[str] = set()
    by_id: dict[str, TaskDefinition] = {}
    for task in graph.tasks:
        if task.task_id in seen:
            raise TaskGraphError(
                "DUPLICATE_TASK_ID", info_message("DUPLICATE_TASK_ID"), task_id=task.task_id
            )
        seen.add(task.task_id)
        by_id[task.task_id] = task

    for task in graph.tasks:
        spec = registry.spec(task.tool)
        if spec is None:
            raise TaskGraphError(
                "UNKNOWN_TOOL", info_message("UNKNOWN_TOOL"), task_id=task.task_id
            )
        if not spec.available or spec.handler is None:
            raise TaskGraphError(
                "TOOL_NOT_AVAILABLE",
                spec.unavailable_reason or info_message("TOOL_NOT_AVAILABLE"),
                task_id=task.task_id,
            )
        for dependency in task.depends_on:
            if dependency not in by_id:
                raise TaskGraphError(
                    "MISSING_DEPENDENCY", info_message("MISSING_DEPENDENCY"), task_id=task.task_id
                )
        _scan_forbidden(task.params, task_id=task.task_id, top_level=True)
        if not isinstance(task.params, dict):
            raise _invalid_task(task.task_id, "参数必须是对象")
        unknown_keys = [key for key in task.params if key not in spec.input_model.model_fields]
        if unknown_keys:
            raise TaskGraphError(
                "INVALID_PARAMS",
                f"参数包含未知字段：{unknown_keys[0][:64]}",
                task_id=task.task_id,
            )
        refs = _scan_references(task.params, task=task, known_ids=seen)
        if not refs:
            validated = _validate_model(spec, task.params, task_id=task.task_id)
            validate_scope_for_params(
                validated.model_dump(mode="json"),
                context=context,
                produced=produced,
                task_id=task.task_id,
            )

    sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter(
        {task.task_id: set(task.depends_on) for task in graph.tasks}
    )
    try:
        order = list(sorter.static_order())
    except graphlib.CycleError as error:
        raise TaskGraphError(
            "DEPENDENCY_CYCLE", info_message("DEPENDENCY_CYCLE")
        ) from error
    return tuple(by_id[task_id] for task_id in order)


def _resolve_path(output: BaseModel, path: str, *, task_id: str) -> object:
    current: object = output.model_dump(mode="json")
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                raise TaskGraphError(
                    "INVALID_REFERENCE", "依赖输出路径不存在", task_id=task_id
                )
            current = current[segment]
        elif isinstance(current, list):
            if not segment.isdigit():
                raise TaskGraphError(
                    "INVALID_REFERENCE", "依赖输出路径不合法", task_id=task_id
                )
            index = int(segment)
            if index < 0 or index >= len(current):
                raise TaskGraphError(
                    "INVALID_REFERENCE", "依赖输出路径不存在", task_id=task_id
                )
            current = current[index]
        else:
            raise TaskGraphError("INVALID_REFERENCE", "依赖输出路径不存在", task_id=task_id)
    return current


def bind_task_params(
    params: Mapping[str, Any],
    *,
    task_id: str,
    outputs: Mapping[str, BaseModel],
) -> dict[str, Any]:
    """严格绑定上游任务输出引用；格式或路径错误时拒绝该下游任务。"""

    def resolve(value: object) -> object:
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TaskGraphError("INVALID_PARAMS", "参数键必须是文本", task_id=task_id)
                if "${" in key:
                    raise TaskGraphError(
                        "INVALID_REFERENCE", info_message("INVALID_REFERENCE"), task_id=task_id
                    )
                result[key] = resolve(item)
            return result
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if isinstance(value, str) and "${" in value:
            match = _REFERENCE_PATTERN.match(value)
            if match is None:
                raise TaskGraphError(
                    "INVALID_REFERENCE", info_message("INVALID_REFERENCE"), task_id=task_id
                )
            source_task, path = match.groups()
            output = outputs.get(source_task)
            if output is None:
                raise TaskGraphError(
                    "UNDECLARED_DEPENDENCY",
                    info_message("UNDECLARED_DEPENDENCY"),
                    task_id=task_id,
                )
            return _resolve_path(output, path, task_id=task_id)
        return value

    bound = resolve(params)
    assert isinstance(bound, dict)
    return bound


def extract_produced_ids(output: BaseModel) -> frozenset[uuid.UUID]:
    found: set[uuid.UUID] = set()

    def walk(value: object, depth: int) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in _OBJECT_KEYS or (key == "id" and depth <= 2):
                    parsed = _parse_uuid(item)
                    if parsed is not None:
                        found.add(parsed)
                elif key in _OBJECT_LIST_KEYS and isinstance(item, list):
                    for element in item:
                        parsed = _parse_uuid(element)
                        if parsed is not None:
                            found.add(parsed)
                walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                walk(item, depth + 1)

    walk(output.model_dump(mode="json"), 0)
    return frozenset(found)


__all__ = [
    "TaskDefinition",
    "TaskGraph",
    "TaskGraphError",
    "bind_task_params",
    "extract_produced_ids",
    "validate_scope_for_params",
    "validate_task_graph",
]
