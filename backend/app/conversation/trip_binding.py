"""会话状态中的计划绑定读写辅助（REST 与工具 handler 共用）。"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state
from app.planning.canvas import CanvasData
from app.planning.result_sets import PlanningResultSet, merge_result_sets
from app.trips.schemas import TripPlan

RESUME_BASELINE_KEY = "trip_resume_baseline"


def resume_baseline_payload(plan: TripPlan) -> dict[str, Any]:
    return {
        "trip_id": str(plan.id),
        "revision": plan.revision,
        "plan": plan.model_dump(mode="json"),
    }


def baseline_plan_for(
    focus: dict[str, Any], trip_id: uuid.UUID
) -> TripPlan | None:
    raw = focus.get(RESUME_BASELINE_KEY)
    if not isinstance(raw, dict) or raw.get("trip_id") != str(trip_id):
        return None
    plan_raw = raw.get("plan")
    if not isinstance(plan_raw, dict):
        return None
    try:
        plan = TripPlan.model_validate(plan_raw)
    except ValidationError:
        return None
    return plan if plan.id == trip_id else None


def refresh_resume_baseline(
    session: Any, rows: list[ConversationState], plan: TripPlan
) -> None:
    """‘更新原计划’保存成功后刷新续编基线，使后续另存副本恢复到最近一次保存内容。"""

    trip_text = str(plan.id)
    payload = resume_baseline_payload(plan)
    for row in rows:
        focus = dict(row.focus or {})
        raw = focus.get(RESUME_BASELINE_KEY)
        if isinstance(raw, dict) and raw.get("trip_id") == trip_text:
            focus[RESUME_BASELINE_KEY] = payload
            update_conversation_state(
                session,
                row.conversation_id,
                focus=focus,
                bump_revision=False,
            )


def clear_resume_baseline(session: Any, row: ConversationState) -> None:
    focus = dict(row.focus or {})
    if RESUME_BASELINE_KEY not in focus:
        return
    focus.pop(RESUME_BASELINE_KEY, None)
    update_conversation_state(
        session,
        row.conversation_id,
        focus=focus,
        bump_revision=False,
    )


def bound_to_trip(
    focus: dict[str, Any], result_refs: list[dict[str, Any]], trip_id: str
) -> bool:
    active = focus.get("active_plan")
    if isinstance(active, dict) and active.get("trip_id") == trip_id:
        return True
    for ref in reversed(result_refs):
        if str(ref.get("kind", "")).strip().lower() not in {"trip", "plan"}:
            continue
        return ref.get("id") == trip_id
    return False


def conversation_refs(row: ConversationState) -> list[dict[str, Any]]:
    return [
        dict(item)
        for item in (row.result_refs or [])
        if isinstance(item, dict)
    ]


def matching_states(
    session: Any, trip_id: uuid.UUID, conversation_id: uuid.UUID | None
) -> list[ConversationState]:
    """仅返回确实引用该 trip 的会话；显式 conversation_id 时只检查该会话。"""

    trip_text = str(trip_id)
    if conversation_id is not None:
        rows = list(
            session.scalars(
                select(ConversationState).where(
                    ConversationState.conversation_id == conversation_id
                )
            )
        )
    else:
        rows = list(session.scalars(select(ConversationState)))
    return [
        row
        for row in rows
        if bound_to_trip(dict(row.focus or {}), conversation_refs(row), trip_text)
    ]


def sync_conversation_binding(
    session: Any,
    rows: list[ConversationState],
    trip_id: uuid.UUID,
    canvas: CanvasData,
    result_set: PlanningResultSet | None = None,
) -> None:
    """保存/重命名/复制后同步已匹配会话的当前绑定，不改历史消息与分支树。"""

    trip_text = str(trip_id)
    for row in rows:
        focus = dict(row.focus or {})
        refs = conversation_refs(row)
        focus["last_canvas"] = canvas.model_dump(mode="json")
        focus["active_plan"] = {"trip_id": trip_text, "revision": canvas.revision}
        if result_set is not None:
            focus["planning_result_sets"] = merge_result_sets(
                focus.get("planning_result_sets"), [result_set]
            )
        refs.append({"kind": "trip", "id": trip_text, "revision": canvas.revision})
        update_conversation_state(
            session,
            row.conversation_id,
            focus=focus,
            result_refs=refs,
            bump_revision=False,
        )


def clear_conversation_binding(
    session: Any, rows: list[ConversationState], trip_id: uuid.UUID
) -> None:
    """删除计划后解除会话绑定，避免旧会话刷新时恢复已删除计划画布。"""

    trip_text = str(trip_id)
    for row in rows:
        focus = dict(row.focus or {})
        active = focus.get("active_plan")
        if isinstance(active, dict) and active.get("trip_id") == trip_text:
            focus.pop("active_plan", None)
        last_canvas = focus.get("last_canvas")
        if isinstance(last_canvas, dict) and last_canvas.get("plan_id") == trip_text:
            focus.pop("last_canvas", None)
        refs = [
            ref
            for ref in conversation_refs(row)
            if not (
                str(ref.get("kind", "")).strip().lower() in {"trip", "plan"}
                and ref.get("id") == trip_text
            )
        ]
        update_conversation_state(
            session,
            row.conversation_id,
            focus=focus,
            result_refs=refs,
            bump_revision=False,
        )


__all__ = [
    "RESUME_BASELINE_KEY",
    "baseline_plan_for",
    "bound_to_trip",
    "clear_conversation_binding",
    "clear_resume_baseline",
    "conversation_refs",
    "matching_states",
    "refresh_resume_baseline",
    "resume_baseline_payload",
    "sync_conversation_binding",
]
