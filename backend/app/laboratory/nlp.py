"""只读 NLP 解析预览：复用 SemanticService 与状态追踪纯函数，不写数据库。"""

from __future__ import annotations

import uuid
from typing import Any, cast

from pydantic import BaseModel, JsonValue

from app.agent import repository
from app.conversation.models import Conversation
from app.conversation.state_models import (
    TrackedSlot,
    object_key_for,
    parse_working_memory,
)
from app.conversation.state_tracker import evolve_conversation_state
from app.core.time import utc_now
from app.database.session import Database
from app.laboratory.errors import LaboratoryConversationNotFound
from app.laboratory.schemas import (
    NlpAssistantView,
    NlpConflictView,
    NlpEntityView,
    NlpModelView,
    NlpParseView,
    NlpSlotView,
    NlpStateDiffView,
)
from app.nlp.schemas import ParseResult, StateUpdate
from app.nlp.service import SemanticService


def _json_value(value: Any) -> JsonValue:
    if isinstance(value, BaseModel):
        return cast(JsonValue, value.model_dump(mode="json"))
    if isinstance(value, (str, int, float, bool)) or value is None:
        return cast(JsonValue, value)
    if isinstance(value, list):
        return [cast(JsonValue, item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return str(value)


def _slot_view(update: StateUpdate) -> NlpSlotView:
    return NlpSlotView(
        op=update.op,
        field=update.field,
        value=_json_value(update.value),
        raw_text=update.raw_text,
        start=update.start,
        end=update.end,
        source=update.source,
        proposed_by=update.proposed_by,
        object_key=object_key_for(update.target),
        target={
            str(key): _json_value(item)
            for key, item in update.target.model_dump(mode="json").items()
        },
        revision=update.revision,
    )


def _state_diff(
    before_focus: dict[str, Any],
    after_slots: dict[str, dict[str, TrackedSlot]],
    updates: list[StateUpdate],
) -> list[NlpStateDiffView]:
    before_slots = parse_working_memory(before_focus).slots
    update_map: dict[tuple[str, str], StateUpdate] = {
        (object_key_for(item.target), item.field): item for item in updates
    }
    keys: list[tuple[str, str]] = []
    for slots in (before_slots, after_slots):
        for object_key, fields in slots.items():
            for field in fields:
                pair = (object_key, field)
                if pair not in keys:
                    keys.append(pair)
    diffs: list[NlpStateDiffView] = []
    for object_key, field in keys:
        before_slot = before_slots.get(object_key, {}).get(field)
        after_slot = after_slots.get(object_key, {}).get(field)
        previous = before_slot.value if before_slot is not None else None
        current = after_slot.value if after_slot is not None else None
        if previous == current:
            continue
        update = update_map.get((object_key, field))
        diffs.append(
            NlpStateDiffView(
                object_key=object_key,
                field=field,
                op=update.op if update is not None else "SET",
                previous_value=_json_value(previous),
                current_value=_json_value(current),
                changed=True,
                source=(
                    update.source
                    if update is not None
                    else after_slot.source
                    if after_slot is not None
                    else None
                ),
                raw_text=(
                    update.raw_text
                    if update is not None
                    else after_slot.raw_text
                    if after_slot is not None
                    else ""
                ),
                start=update.start if update is not None else None,
                end=update.end if update is not None else None,
            )
        )
    return diffs


def _model_execution(status: str) -> tuple[str, str]:
    if status == "OK":
        return "PREDICTED", "PREDICTED"
    if status == "MISSING":
        return "RULE_ONLY", "NOT_RUN"
    return "DEGRADED", "DEGRADED"


async def preview_nlp(
    database: Database,
    semantic_service: SemanticService,
    *,
    text: str,
    conversation_id: uuid.UUID | None,
) -> NlpParseView:
    snapshot = repository.StateSnapshot({}, {}, None, [], 1)
    previous_available = False
    if conversation_id is not None:
        with database.session() as session:
            conversation = session.get(Conversation, conversation_id)
            if conversation is None:
                raise LaboratoryConversationNotFound()
        snapshot = repository.load_state_snapshot(database, conversation_id)
        previous_available = True
    now = utc_now()
    parse_result: ParseResult = await semantic_service.parse(
        text,
        session_time=now,
        revision=snapshot.revision,
        allow_assist=False,
    )
    _trip_context, confirmed = repository.load_bound_trip(database, snapshot)
    evolution = evolve_conversation_state(
        focus=snapshot.focus,
        slots=snapshot.slots,
        summary=snapshot.summary,
        result_refs=snapshot.result_refs,
        parse_result=parse_result,
        confirmed_plan=confirmed or None,
    )
    mode, execution = _model_execution(parse_result.local_model.status)
    real_prediction = execution == "PREDICTED"
    probabilities = (
        {
            key: float(value)
            for key, value in parse_result.supervisor.probabilities.items()
        }
        if real_prediction and parse_result.supervisor.probabilities
        else None
    )
    thresholds = (
        {
            key: float(value)
            for key, value in parse_result.supervisor.thresholds.items()
        }
        if real_prediction and parse_result.supervisor.thresholds
        else None
    )
    entities = (
        [
            NlpEntityView(
                type=item.type.value,
                start=item.start,
                end=item.end,
                text=item.text,
            )
            for item in parse_result.supervisor.entities
        ]
        if real_prediction
        else []
    )
    after_slots = evolution.outcome.working_memory.slots
    return NlpParseView(
        text=parse_result.raw_text,
        session_time=parse_result.session_time,
        timezone=parse_result.timezone,
        mode=cast(Any, mode),
        real_prediction=real_prediction,
        rule_demo=not real_prediction,
        model=NlpModelView(
            status=parse_result.local_model.status,
            execution=cast(Any, execution),
            reason=parse_result.local_model.reason,
            device=parse_result.local_model.device,
            latency_ms=parse_result.local_model.latency_ms,
            artifact_version=parse_result.local_model.artifact_version,
            ran=real_prediction,
            degraded=parse_result.local_model.status != "OK",
        ),
        assistant=NlpAssistantView(
            status=parse_result.assistant.status,
            reason=parse_result.assistant.reason,
            applied_fields=list(parse_result.assistant.applied_fields),
            rejected_reasons=list(parse_result.assistant.rejected_reasons),
        ),
        degraded=parse_result.degraded,
        degraded_reasons=list(parse_result.degraded_reasons),
        business_intents=[item.value for item in parse_result.business_intents],
        model_intents=(
            [item.value for item in parse_result.supervisor.labels]
            if real_prediction
            else []
        ),
        confidences=probabilities,
        thresholds=thresholds,
        entities=entities,
        slots=[_slot_view(item) for item in parse_result.normalized_fields],
        missing_fields=list(parse_result.missing_fields),
        next_question_fields=list(parse_result.next_question_fields),
        clarification_fields=list(parse_result.clarification_fields),
        conflicts=[
            NlpConflictView(code=item.code, message=item.message, fields=list(item.fields))
            for item in parse_result.conflicts
        ],
        applied=parse_result.applied,
        state_diff=_state_diff(
            snapshot.focus,
            after_slots,
            list(parse_result.state_updates),
        ),
        previous_state_available=previous_available,
    )


__all__ = ["LaboratoryConversationNotFound", "preview_nlp"]
