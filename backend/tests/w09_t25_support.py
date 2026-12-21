from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from knowledge_test_support import sample_chunk, sample_meta, write_corpus
from rag_retrieval_support import HashingEncoder, WeightedReranker
from sqlalchemy import text
from tools_api_support import FIXED_NOW

from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.conversation.state import update_conversation_state
from app.conversation.state_models import PendingOperation, parse_working_memory
from app.core.config import Settings
from app.database.session import Database
from app.rag.build_index import build_knowledge_index
from app.rag.importer import import_knowledge
from app.rag.tools import KnowledgeToolService


def write_w09_corpus(root: Path) -> Path:
    return write_corpus(
        root,
        [
            (
                sample_meta(
                    id="w09-pet",
                    category="行李与物品",
                    title="携带动物乘车规定",
                    source_url="https://example.test/w09/pet",
                    keywords=["宠物", "动物"],
                ),
                [
                    sample_chunk(
                        "w09-pet-1",
                        1,
                        "可以携带宠物乘车吗？\n"
                        "活动物不得随身携带乘车，请勿携带宠物进站。",
                        section="常见问题 > 随身携带品 > 宠物",
                    )
                ],
            ),
            (
                sample_meta(
                    id="w09-refund-fee",
                    category="退票与改签",
                    title="售票窗口退票",
                    source_url="https://example.test/w09/refund-fee",
                    keywords=["退票", "退票费"],
                ),
                [
                    sample_chunk(
                        "w09-refund-fee-1",
                        1,
                        "退票费怎么收？\n"
                        "开车前8天（含）以上退票的，不收取退票费；开车前48小时以上的按票价5%计。",
                        section="常见问题 > 退票 > 退票费怎么收",
                    )
                ],
            ),
            (
                sample_meta(
                    id="w09-prohibit",
                    category="退票与改签",
                    title="退票限制",
                    source_url="https://example.test/w09/prohibit",
                    keywords=["退票", "开车后"],
                ),
                [
                    sample_chunk(
                        "w09-prohibit-1",
                        1,
                        "退票限制：车票发站开车后不办理退票。",
                        section="规程 > 退票限制",
                    )
                ],
            ),
            (
                sample_meta(
                    id="w09-exception",
                    category="退票与改签",
                    title="晚点退票",
                    source_url="https://example.test/w09/exception",
                    keywords=["退票", "晚点"],
                ),
                [
                    sample_chunk(
                        "w09-exception-1",
                        1,
                        "列车开车后因列车晚点导致未乘车旅客退票时，"
                        "应在车票发站列车实际开车前办理，退还全部票款，不收退票费。",
                        section="规程 > 晚点退票",
                    )
                ],
            ),
        ],
    )


def registry_factory(
    settings: Settings,
    corpus_dir: Path,
    *,
    with_index: bool = True,
    spy_names: tuple[str, ...] = (),
    spy_calls: list[str] | None = None,
) -> Callable[[Database], ToolRegistry]:
    def factory(database: Database) -> ToolRegistry:
        knowledge = None
        if with_index:
            summary = import_knowledge(corpus_dir, database)
            assert summary.ok, summary
            encoder = HashingEncoder()
            build_knowledge_index(database, settings.knowledge_index_dir, encoder)
            reranker = WeightedReranker(
                [
                    ("宠物", 20.0),
                    ("动物", 10.0),
                    ("退票费", 8.0),
                    ("退票", 6.0),
                    ("开车后", 6.0),
                    ("晚点", 6.0),
                    ("停运", 4.0),
                    ("运行中断", 4.0),
                ]
            )
            knowledge = KnowledgeToolService(
                database,
                index_dir=settings.knowledge_index_dir,
                encoder=encoder,
                reranker=reranker,
                clock=lambda: FIXED_NOW,
            )
        registry = create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=settings,
            knowledge_service=knowledge,
        )

        def forbidden(payload: Any, context: Any, name: str = "") -> Any:
            if spy_calls is not None:
                spy_calls.append(name)
            raise AssertionError(f"不应调用工具：{name}")

        for name in spy_names:
            registry.override(
                name,
                available=True,
                handler=lambda payload, context, _name=name: forbidden(
                    payload, context, _name
                ),
            )
        return registry

    return factory


def detail_state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def messages(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def attach_pending(
    database: Database, conversation_id: str, state: dict[str, Any]
) -> PendingOperation:
    pending = PendingOperation(
        operation_id="op-w09-keep",
        operation_type="BOOK_TICKET",
        status="PENDING",
        targets=[{"passenger": "本人", "segment": "RETURN"}],
        quote={"amount_fen": 12300},
        expires_at=(datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
    )
    working = parse_working_memory(state["focus"])
    working = working.model_copy(update={"pending_operation": pending})
    with database.session() as session:
        update_conversation_state(
            session,
            uuid.UUID(conversation_id),
            focus={
                **state["focus"],
                "working_memory": working.model_dump(mode="json"),
            },
        )
    return pending


def row_counts(database: Database) -> dict[str, int]:
    tables = (
        "trips",
        "trip_segments",
        "trip_legs",
        "messages",
        "tool_executions",
        "orders",
        "tickets",
    )
    with database.session() as session:
        names = {
            str(row[0])
            for row in session.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).all()
        }
        return {
            name: int(
                session.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar_one()
            )
            if name in names
            else 0
            for name in tables
        }
