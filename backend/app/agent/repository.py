from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.context_loader import RunContext as RunContext
from app.agent.context_loader import load_context as load_context
from app.agent.tool_state_records import ToolStateRecords, apply_tool_records_to_state
from app.conversation.context_builder import TripContext
from app.conversation.message_ids import assistant_client_message_id
from app.conversation.models import AgentRun, Conversation, ConversationState, Message
from app.conversation.state import update_conversation_state
from app.conversation.state_models import json_value, parse_session_memory
from app.conversation.state_tracker import evolve_conversation_state
from app.core.time import to_utc, utc_now
from app.database.session import Database
from app.laboratory.retrieval import store_retrieval_snapshot
from app.laboratory.schemas import RetrievalAnalysisSnapshot
from app.nlp.schemas import ParseResult
from app.trips.errors import TripNotFound, TripValidationError
from app.trips.schemas import TripPlan

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
ASSISTANT_ROLE = "assistant"
USER_ROLE = "user"
TASK_PENDING_STATUSES = ("PENDING", "RUNNING")


@dataclass(frozen=True)
class RunRecord:
    id: uuid.UUID
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    status: str
    started_at: datetime
    finished_at: datetime | None
    last_sequence: int
    token_usage: dict[str, object] | None
    error_code: str | None


@dataclass(frozen=True)
class RunDetail:
    run: RunRecord
    assistant_message_id: uuid.UUID | None
    assistant_citations: list[object]


@dataclass(frozen=True)
class StateSnapshot:
    focus: dict[str, object]
    slots: dict[str, object]
    summary: str | None
    result_refs: list[dict[str, object]]
    revision: int


def load_state_snapshot(database: Database, conversation_id: uuid.UUID) -> StateSnapshot:
    with database.session() as session:
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        if row is None:
            return StateSnapshot({}, {}, None, [], 1)
        return StateSnapshot(
            focus=dict(row.focus or {}),
            slots=dict(row.slots or {}),
            summary=row.summary,
            result_refs=[dict(item) for item in (row.result_refs or []) if isinstance(item, dict)],
            revision=row.revision,
        )


def _bound_trip_plan(session: Session, result_refs: list[dict[str, object]]) -> TripPlan | None:
    selected: tuple[uuid.UUID, int | None] | None = None
    for item in reversed(result_refs):
        kind = str(item.get("kind", "")).strip().lower()
        if kind not in {"trip", "plan"}:
            continue
        raw_id = item.get("id")
        revision = item.get("revision")
        if not isinstance(raw_id, str):
            continue
        try:
            trip_id = uuid.UUID(raw_id)
        except ValueError:
            continue
        if revision is not None and (
            isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
        ):
            continue
        selected = (trip_id, revision)
        break
    if selected is None:
        return None
    from app.trips import service as trips_service

    try:
        plan = trips_service.get_trip(session, selected[0])
    except (TripNotFound, TripValidationError):
        return None
    if selected[1] is not None and plan.revision != selected[1]:
        return None
    return plan


def _trip_context(plan: TripPlan) -> TripContext:
    segments: list[JsonValue] = [
        json_value(
            {
                "position": segment.position,
                "origin": segment.origin.model_dump(mode="json"),
                "destination": segment.destination.model_dump(mode="json"),
                "departure_date": segment.constraints.departure_date.isoformat(),
                "legs": len(segment.legs),
            }
        )
        for segment in plan.segments
    ]
    preferences: dict[str, JsonValue] = {}
    if plan.preferred_budget is not None:
        preferences["preferred_budget"] = json_value(
            plan.preferred_budget.model_dump(mode="json")
        )
    return TripContext(
        plan_id=str(plan.id),
        revision=plan.revision,
        passengers=[item.display_name for item in plan.passengers],
        segments=segments,
        preferences=preferences,
    )


def _confirmed_plan_facts(plan: TripPlan) -> dict[str, JsonValue]:
    if not plan.segments:
        return {}
    first = plan.segments[0]
    return {
        "origin": json_value(first.origin.model_dump(mode="json")),
        "destination": json_value(first.destination.model_dump(mode="json")),
        "departure_date": first.constraints.departure_date.isoformat(),
        "passenger_count": len(plan.passengers),
    }


def load_bound_trip(
    database: Database, snapshot: StateSnapshot
) -> tuple[TripContext | None, dict[str, JsonValue]]:
    with database.session() as session:
        plan = _bound_trip_plan(session, snapshot.result_refs)
    if plan is None:
        return None, {}
    return _trip_context(plan), _confirmed_plan_facts(plan)


def assistant_message_id(run_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"railmind:assistant:{run_id}")


def _run_record(row: AgentRun) -> RunRecord:
    usage = dict(row.token_usage) if isinstance(row.token_usage, dict) else None
    return RunRecord(
        id=row.id,
        conversation_id=row.conversation_id,
        message_id=row.message_id,
        status=row.status,
        started_at=to_utc(row.started_at),
        finished_at=to_utc(row.finished_at) if row.finished_at is not None else None,
        last_sequence=row.last_sequence,
        token_usage=usage,
        error_code=row.error_code,
    )


def get_run_record(database: Database, run_id: uuid.UUID) -> RunRecord | None:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        return _run_record(row) if row is not None else None


def get_run_detail(database: Database, run_id: uuid.UUID) -> RunDetail | None:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return None
        assistant = session.scalar(
            select(Message).where(
                Message.conversation_id == row.conversation_id,
                Message.client_message_id == assistant_client_message_id(run_id),
            )
        )
        return RunDetail(
            run=_run_record(row),
            assistant_message_id=assistant.id if assistant is not None else None,
            assistant_citations=list(assistant.citations or []) if assistant is not None else [],
        )


def mark_running(database: Database, run_id: uuid.UUID) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.status = "RUNNING"
        return True


def update_last_sequence(database: Database, run_id: uuid.UUID, sequence: int) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.last_sequence = sequence
        return True


def _save_semantic_focus(
    session: Session,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    semantic_snapshot: dict[str, object],
    *,
    parse_result: ParseResult | None = None,
    track_state: bool = True,
    summary_update: str | None = None,
    tool_records: ToolStateRecords | None = None,
    summary_cursor: int | None = None,
    knowledge_snapshot: dict[str, object] | None = None,
    retrieval_snapshot: RetrievalAnalysisSnapshot | None = None,
) -> None:
    row = session.scalar(
        select(ConversationState).where(ConversationState.conversation_id == conversation_id)
    )
    if row is None:
        return
    focus: dict[str, object] = dict(row.focus or {})
    slots = dict(row.slots or {})
    summary = row.summary
    result_refs = [
        dict(item) for item in (row.result_refs or []) if isinstance(item, dict)
    ]
    if track_state and parse_result is not None:
        bound_plan = _bound_trip_plan(session, result_refs)
        evolution = evolve_conversation_state(
            focus=focus,
            slots=slots,
            summary=summary,
            result_refs=result_refs,
            parse_result=parse_result,
            confirmed_plan=(
                _confirmed_plan_facts(bound_plan) if bound_plan is not None else None
            ),
            summary_update=summary_update,
        )
        focus = dict(evolution.focus)
        slots = dict(evolution.slots)
        summary = evolution.summary
        result_refs = list(evolution.result_refs)
    elif summary_update is not None:
        summary = summary_update
    focus_raw: dict[str, object] = focus
    if tool_records is not None:
        focus_raw, result_refs = apply_tool_records_to_state(
            focus_raw, result_refs, tool_records
        )
    if summary_cursor is not None:
        current_session = parse_session_memory(focus_raw)
        if (
            current_session.summarized_message_count != summary_cursor
            or summary_cursor > 0
            or "session_memory" in focus_raw
        ):
            updated_session = current_session.model_copy(
                update={"summarized_message_count": max(0, summary_cursor)}
            )
            focus_raw["session_memory"] = updated_session.model_dump(mode="json")
    if semantic_snapshot:
        focus_raw["last_semantic_parse"] = semantic_snapshot
    if knowledge_snapshot is not None:
        focus_raw["last_knowledge_qa"] = knowledge_snapshot
    if retrieval_snapshot is not None:
        focus_raw["retrieval_analyses"] = store_retrieval_snapshot(
            focus_raw.get("retrieval_analyses"), run_id, retrieval_snapshot
        )
    update_conversation_state(
        session,
        conversation_id,
        focus=focus_raw,
        slots=slots,
        summary=summary,
        result_refs=result_refs,
    )


def apply_tool_state_records(
    database: Database,
    run_id: uuid.UUID,
    tool_records: ToolStateRecords,
) -> bool:
    """取消轮次也持久化已提交工具产生的待办同步与结果引用（独立短事务）。"""

    with database.session() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return False
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == run.conversation_id
            )
        )
        if row is None:
            return False
        focus = dict(row.focus or {})
        result_refs = [
            dict(item) for item in (row.result_refs or []) if isinstance(item, dict)
        ]
        updated_focus, updated_refs = apply_tool_records_to_state(
            focus, result_refs, tool_records
        )
        update_conversation_state(
            session,
            run.conversation_id,
            focus=updated_focus,
            result_refs=updated_refs,
        )
        return True


def persist_assistant_message(
    database: Database,
    run_id: uuid.UUID,
    *,
    content: str,
    status: str,
    citations: Sequence[object] = (),
    semantic_snapshot: dict[str, object] | None = None,
    parse_result: ParseResult | None = None,
    track_state: bool = True,
    summary_update: str | None = None,
    tool_records: ToolStateRecords | None = None,
    summary_cursor: int | None = None,
    knowledge_snapshot: dict[str, object] | None = None,
    retrieval_snapshot: RetrievalAnalysisSnapshot | None = None,
) -> uuid.UUID | None:
    if not content.strip():
        return None
    with database.session() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        client_message_id = assistant_client_message_id(run_id)
        existing = session.scalar(
            select(Message).where(
                Message.conversation_id == run.conversation_id,
                Message.client_message_id == client_message_id,
            )
        )
        now = utc_now()
        if existing is not None:
            existing.content = content
            existing.status = status
            existing.citations = list(citations)
            if semantic_snapshot is not None or retrieval_snapshot is not None:
                _save_semantic_focus(
                    session,
                    run.conversation_id,
                    run_id,
                    semantic_snapshot or {},
                    parse_result=parse_result,
                    track_state=track_state,
                    summary_update=summary_update,
                    tool_records=tool_records,
                    summary_cursor=summary_cursor,
                    knowledge_snapshot=knowledge_snapshot,
                    retrieval_snapshot=retrieval_snapshot,
                )
            return existing.id
        message = Message(
            id=assistant_message_id(run_id),
            conversation_id=run.conversation_id,
            client_message_id=client_message_id,
            role=ASSISTANT_ROLE,
            content=content,
            citations=list(citations),
            status=status,
            feedback=None,
            created_at=now,
        )
        session.add(message)
        conversation = session.get(Conversation, run.conversation_id)
        if conversation is not None:
            conversation.updated_at = now
        session.flush()
        if semantic_snapshot is not None or retrieval_snapshot is not None:
            _save_semantic_focus(
                session,
                run.conversation_id,
                run_id,
                semantic_snapshot or {},
                parse_result=parse_result,
                track_state=track_state,
                summary_update=summary_update,
                tool_records=tool_records,
                summary_cursor=summary_cursor,
                knowledge_snapshot=knowledge_snapshot,
                retrieval_snapshot=retrieval_snapshot,
            )
        return message.id


def finalize_run(
    database: Database,
    run_id: uuid.UUID,
    *,
    status: str,
    error_code: str | None,
    token_usage: dict[str, object] | None,
    last_sequence: int,
) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.status = status
        row.error_code = error_code
        row.token_usage = token_usage
        row.last_sequence = last_sequence
        row.finished_at = utc_now()
        return True


def _existing_assistant(
    session: Session,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
) -> Message | None:
    return session.scalar(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_message_id == assistant_client_message_id(run_id),
        )
    )


def recover_interrupted_runs(database: Database) -> int:
    """启动核对：遗留非终态执行不重放写入，只按已有结果收敛状态。"""

    recovered = 0
    with database.session() as session:
        rows = list(
            session.scalars(
                select(AgentRun).where(AgentRun.status.in_(TASK_PENDING_STATUSES))
            )
        )
        now = utc_now()
        for row in rows:
            assistant = _existing_assistant(session, row.conversation_id, row.id)
            if assistant is not None:
                if assistant.status in TERMINAL_STATUSES:
                    derived = assistant.status
                else:
                    derived = "COMPLETED"
                row.status = derived
                if derived == "FAILED":
                    if row.error_code is None:
                        row.error_code = "INTERRUPTED"
                else:
                    row.error_code = None
                row.finished_at = row.finished_at or assistant.created_at
            else:
                row.status = "FAILED"
                row.error_code = "INTERRUPTED"
                row.finished_at = now
            recovered += 1
    return recovered
