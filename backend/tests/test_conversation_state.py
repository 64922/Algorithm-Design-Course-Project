from __future__ import annotations

import uuid

import pytest
from sqlalchemy import inspect
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

from app.conversation import service
from app.conversation.state import read_conversation_state, update_conversation_state
from app.core.config import Settings
from app.database.migrate import current_revision, head_revision, upgrade_database
from app.database.session import Database


def test_migration_creates_conversation_states_and_agent_runs(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        tables = set(inspector.get_table_names())
        assert {"conversations", "messages", "conversation_states", "agent_runs"} <= tables
        assert current_revision(database.engine) == head_revision()

        state_columns = {
            column["name"] for column in inspector.get_columns("conversation_states")
        }
        assert {
            "id",
            "conversation_id",
            "focus",
            "slots",
            "summary",
            "result_refs",
            "revision",
        } <= state_columns
        state_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("conversation_states")
        }
        assert "uq_conversation_states_conversation_id" in state_uniques

        run_columns = {column["name"] for column in inspector.get_columns("agent_runs")}
        assert {
            "id",
            "conversation_id",
            "message_id",
            "status",
            "started_at",
            "finished_at",
            "last_sequence",
            "token_usage",
            "error_code",
        } <= run_columns
        run_indexes = {index["name"] for index in inspector.get_indexes("agent_runs")}
        assert "ix_agent_runs_conversation_started_at" in run_indexes

        state_fks = inspector.get_foreign_keys("conversation_states")
        assert any(
            fk["constrained_columns"] == ["conversation_id"]
            and fk["referred_table"] == "conversations"
            and fk["options"].get("ondelete") == "CASCADE"
            for fk in state_fks
        )
        run_fks = inspector.get_foreign_keys("agent_runs")
        assert any(
            fk["constrained_columns"] == ["conversation_id"]
            and fk["referred_table"] == "conversations"
            and fk["options"].get("ondelete") == "CASCADE"
            for fk in run_fks
        )
        assert any(
            fk["constrained_columns"] == ["message_id"]
            and fk["referred_table"] == "messages"
            and fk["options"].get("ondelete") == "CASCADE"
            for fk in run_fks
        )
    finally:
        database.dispose()


def test_repeated_migration_preserves_conversation_state_and_runs(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            conversation = service.create_conversation(session, title="保留状态")
            update_conversation_state(
                session,
                conversation.id,
                focus={"plan_id": "plan-1"},
                slots={"origin": "武汉"},
                summary="已核对去程",
                result_refs=[{"kind": "plan", "id": "plan-1"}],
            )
            submitted = service.submit_message(
                session,
                conversation.id,
                client_message_id="client-preserve-1",
                content="周末去上海",
                source="text",
            )
            conversation_id = conversation.id
            message_id = submitted.message.id
            run_id = submitted.run.id

        upgrade_database(settings.database_url)
        upgrade_database(settings.database_url)

        with database.session() as session:
            state = read_conversation_state(session, conversation_id)
            assert state is not None
            assert state.focus == {"plan_id": "plan-1"}
            assert state.slots == {"origin": "武汉"}
            assert state.summary == "已核对去程"
            assert state.revision == 2
        with database.engine.connect() as connection:
            from sqlalchemy import text

            message_count = connection.execute(
                text("SELECT COUNT(*) FROM messages WHERE id = :id"), {"id": message_id.hex}
            ).scalar_one()
            run_count = connection.execute(
                text("SELECT COUNT(*) FROM agent_runs WHERE id = :id"), {"id": run_id.hex}
            ).scalar_one()
        assert message_count == 1
        assert run_count == 1
        assert current_revision(database.engine) == head_revision()
    finally:
        database.dispose()


def test_new_conversation_state_is_empty_and_revisions_increment(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            conversation = service.create_conversation(session, title="新会话")
            state = read_conversation_state(session, conversation.id)
            assert state is not None
            assert state.focus == {}
            assert state.slots == {}
            assert state.summary is None
            assert state.result_refs == []
            assert state.revision == 1

        with database.session() as session:
            updated = update_conversation_state(
                session,
                conversation.id,
                focus={"active_plan_id": "plan-a"},
                slots={"origin": "武汉", "destination": "上海", "preferences": {"seat": "二等座"}},
                summary="用户计划周末去上海",
                result_refs=[{"kind": "plan", "position": 1, "id": "plan-a"}],
            )
            assert updated.revision == 2

        with database.session() as session:
            again = update_conversation_state(
                session, conversation.id, summary="更新后的摘要"
            )
            assert again.revision == 3
            assert again.focus == {"active_plan_id": "plan-a"}
            assert again.slots["preferences"] == {"seat": "二等座"}
            assert again.summary == "更新后的摘要"
    finally:
        database.dispose()


def test_conversation_state_is_isolated_and_disappears_after_delete(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            first = service.create_conversation(session, title="武汉行程")
            second = service.create_conversation(session, title="学生票咨询")
            first_id = first.id
            second_id = second.id

        with database.session() as session:
            update_conversation_state(
                session,
                first_id,
                focus={"plan_id": "plan-wuhan"},
                slots={"origin": "武汉", "preferences": {"seat": "一等座"}},
                summary="第一会话事实",
                result_refs=[{"kind": "plan", "id": "plan-wuhan"}],
            )

        with database.session() as session:
            update_conversation_state(
                session,
                second_id,
                focus={"topic": "学生票"},
                slots={"question": "优惠区间"},
                summary="第二会话事实",
            )

        with database.session() as session:
            fresh = service.create_conversation(session, title="第三会话")
            fresh_id = fresh.id

        with database.session() as session:
            first_state = read_conversation_state(session, first_id)
            second_state = read_conversation_state(session, second_id)
            fresh_state = read_conversation_state(session, fresh_id)
            assert first_state is not None and second_state is not None
            assert fresh_state is not None
            assert first_state.focus == {"plan_id": "plan-wuhan"}
            assert first_state.slots["origin"] == "武汉"
            assert first_state.slots["preferences"] == {"seat": "一等座"}
            assert first_state.summary == "第一会话事实"
            assert second_state.focus == {"topic": "学生票"}
            assert "origin" not in second_state.slots
            assert second_state.summary == "第二会话事实"
            # 新会话不继承旧焦点、槽位、摘要或偏好。
            assert fresh_state.focus == {}
            assert fresh_state.slots == {}
            assert fresh_state.summary is None
            assert fresh_state.result_refs == []

        with database.session() as session:
            service.delete_conversation(session, first_id)

        with database.session() as session:
            assert read_conversation_state(session, first_id) is None
            remaining = read_conversation_state(session, second_id)
            assert remaining is not None
            assert remaining.focus == {"topic": "学生票"}
    finally:
        database.dispose()


def test_invalid_state_payload_is_rejected_without_overwriting(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            conversation = service.create_conversation(session, title="校验状态")
            conversation_id = conversation.id
            update_conversation_state(session, conversation_id, slots={"origin": "武汉"})

        invalid_payloads = [
            {"focus": ["not-an-object"]},
            {"slots": "not-an-object"},
            {"result_refs": {"not": "a-list"}},
            {"result_refs": ["not-an-object"]},
            {"summary": 123},
            {"focus": {"bad": object()}},
        ]
        for payload in invalid_payloads:
            with pytest.raises((service.StateValidationError, ValueError)):
                with database.session() as session:
                    update_conversation_state(session, conversation_id, **payload)

        with database.session() as session:
            state = read_conversation_state(session, conversation_id)
            assert state is not None
            assert state.slots == {"origin": "武汉"}
            assert state.focus == {}
            assert state.revision == 2
    finally:
        database.dispose()


def test_state_foreign_keys_enforce_existing_conversation(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with pytest.raises(service.ConversationNotFound):
            with database.session() as session:
                update_conversation_state(
                    session, uuid.uuid4(), focus={"plan": "missing-conversation"}
                )
        with pytest.raises(IntegrityError):
            with database.session() as session:
                session.execute(
                    sa_text(
                        "INSERT INTO conversation_states "
                        "(id, conversation_id, focus, slots, summary, result_refs, revision) "
                        "VALUES (:id, :conversation_id, '{}', '{}', NULL, '[]', 1)"
                    ),
                    {"id": uuid.uuid4().hex, "conversation_id": uuid.uuid4().hex},
                )
    finally:
        database.dispose()
