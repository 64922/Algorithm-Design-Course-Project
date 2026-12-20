from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import AgentContext, ToolRegistry, create_tool_registry
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import DataSource, ToolStatus, TrainType
from app.railway.schemas import SearchTrainsData, SearchTrainsOutput, StationInfo, Train

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def database_registry(settings: Settings) -> tuple[Database, ToolRegistry]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    registry = create_tool_registry(
        database, clock=lambda: FIXED_NOW, settings=settings
    )
    return database, registry


def context(**overrides: Any) -> AgentContext:
    values: dict[str, Any] = {
        "run_id": uuid.uuid4(),
        "conversation_id": uuid.uuid4(),
        "state_revision": 1,
    }
    values.update(overrides)
    return AgentContext(**values)


def seed_run(database: Database) -> tuple[uuid.UUID, uuid.UUID]:
    from app.conversation.models import AgentRun, Conversation, Message

    conversation_id = uuid.uuid4()
    message_id = uuid.uuid4()
    run_id = uuid.uuid4()
    now = datetime.now(UTC)
    with database.session() as session:
        session.add(
            Conversation(id=conversation_id, title="调度测试", created_at=now, updated_at=now)
        )
        session.flush()
        session.add(
            Message(
                id=message_id,
                conversation_id=conversation_id,
                client_message_id="m-1",
                role="user",
                content="查询",
                citations=[],
                status="COMPLETED",
                feedback=None,
                created_at=now,
            )
        )
        session.flush()
        session.add(
            AgentRun(
                id=run_id,
                conversation_id=conversation_id,
                message_id=message_id,
                status="RUNNING",
                started_at=now,
                finished_at=None,
                last_sequence=0,
                token_usage=None,
                error_code=None,
            )
        )
    return conversation_id, run_id


def search_params(date: str = "2026-12-25") -> dict[str, Any]:
    return {
        "origin": "武汉",
        "destination": "上海",
        "departure_date": date,
        "passenger_count": 1,
    }


def search_output() -> SearchTrainsOutput:
    origin = StationInfo(id=uuid.uuid4(), station_code="WHN", name="武汉", city="武汉")
    destination = StationInfo(id=uuid.uuid4(), station_code="SHH", name="上海", city="上海")
    train = Train(
        candidate_id=uuid.uuid4(),
        train_number="G1001",
        train_type=TrainType.G,
        train_type_name="高铁",
        origin_station=origin,
        destination_station=destination,
        departure_at=datetime(2026, 12, 25, 8, 0, tzinfo=UTC),
        arrival_at=datetime(2026, 12, 25, 12, 0, tzinfo=UTC),
        duration_minutes=240,
        seats=[],
        source=DataSource.LOCAL_SIMULATED,
        queried_at=FIXED_NOW,
    )
    return SearchTrainsOutput(
        status=ToolStatus.SUCCESS,
        data=SearchTrainsData(
            departure_date="2026-12-25",
            passenger_count=1,
            items=[train],
            location_candidates=[],
            source=DataSource.LOCAL_SIMULATED,
            queried_at=FIXED_NOW,
        ),
        error=None,
        missing_fields=[],
        degraded=False,
    )


def run_async(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def search_tasks(count: int) -> list[TaskDefinition]:
    return [
        TaskDefinition(
            task_id=f"search_{index}",
            tool="search_trains",
            params=search_params(f"2026-12-{21 + index}"),
        )
        for index in range(count)
    ]
