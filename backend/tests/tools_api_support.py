from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

from fastapi.testclient import TestClient
from test_business_semantics import FakeLocalPredictor

from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.railway.seed import seed_simulated_railway

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
ANSWER_TASK = {
    "task_id": "answer_generation",
    "tool": "deepseek_chat",
    "display_text": "生成回复",
}


@contextmanager
def app_with_tools(
    settings: Settings,
    model: Any,
    *,
    registry_factory: Any = None,
    planner: Any = None,
    max_read_concurrency: int = 4,
) -> Iterator[tuple[Database, ToolRegistry, Any, TestClient]]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    registry = (
        registry_factory(database)
        if registry_factory is not None
        else create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
    )
    semantic_service = SemanticService(local_predictor=FakeLocalPredictor())
    app = create_app(
        settings,
        database=database,
        chat_model=model,
        semantic_service=semantic_service,
        tool_registry=registry,
        tool_planner=planner,
        max_read_concurrency=max_read_concurrency,
    )
    with TestClient(app) as client:
        yield database, registry, app, client


def semantic_payload(system_content: str) -> dict[str, Any]:
    marker = "【本轮业务语义解析"
    assert marker in system_content
    rest = system_content[system_content.index(marker):]
    return dict(json.loads(rest.split("\n", 1)[1].strip()))


def tool_context_payload(system_content: str) -> dict[str, Any]:
    marker = "【本轮受控工具执行结果"
    assert marker in system_content
    rest = system_content[system_content.index(marker):]
    # 截取到语义段之前，确保工具上下文位于语义标记之前。
    assert "【本轮业务语义解析" in rest
    json_text = rest.split("【本轮业务语义解析", 1)[0].split("\n", 1)[1].strip()
    return dict(json.loads(json_text))


class StaticPlanner:
    def __init__(self, tasks: list[TaskDefinition]) -> None:
        self._tasks = tasks

    def plan(self, parse_result: Any, binding: Any, registry: Any, context: Any) -> Any:
        from app.agent.tool_planner import PlannedExecution

        return PlannedExecution(graph=TaskGraph(tasks=list(self._tasks)))
