"""服务端绑定上下文构造：会话结果引用、版本校验、对象范围与订单引用。"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from app.agent.context_scopes import canvas_scopes
from app.agent.primitives import parse_uuid
from app.agent.state_stage import ConversationBinding
from app.agent.ticketing_context import ChangeCandidateItem, TicketScopeItem
from app.agent.tool_registry import AgentContext
from app.rag.qa_contracts import KnowledgeQueryResolution
from app.trips.seed import passenger_id_for


def build_agent_context(
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    binding: ConversationBinding,
    *,
    allow_write_tools: bool = True,
    knowledge_resolution: KnowledgeQueryResolution | None = None,
    cancel_event: object | None = None,
    railway_source: str = "LOCAL_SIMULATED",
    cancel_check: Callable[[], bool] | None = None,
    order_ids: frozenset[uuid.UUID] | None = None,
    order_references: dict[str, uuid.UUID] | None = None,
    ticket_ids: frozenset[uuid.UUID] | None = None,
    ticket_scope: tuple[TicketScopeItem, ...] = (),
    change_candidate_ids: frozenset[uuid.UUID] | None = None,
    change_candidates: tuple[ChangeCandidateItem, ...] = (),
) -> AgentContext:
    allowed: dict[str, set[uuid.UUID]] = {
        "trip": set(),
        "order": set(),
        "ticket": set(),
        "candidate": set(),
        "option": set(),
        "passenger": set(),
    }
    kind_map = {
        "trip": "trip",
        "plan": "trip",
        "order": "order",
        "ticket": "ticket",
        "candidate": "candidate",
        "option": "option",
        "passenger": "passenger",
    }
    active_plan = binding.focus.get("active_plan")
    active_trip_id: uuid.UUID | None = None
    active_revision: int | None = None
    if isinstance(active_plan, dict):
        raw_trip_id = active_plan.get("trip_id")
        raw_revision = active_plan.get("revision")
        if (
            isinstance(raw_trip_id, str)
            and isinstance(raw_revision, int)
            and not isinstance(raw_revision, bool)
            and raw_revision >= 1
        ):
            try:
                active_trip_id = uuid.UUID(raw_trip_id)
                active_revision = raw_revision
            except ValueError:
                pass
    trip_revisions: dict[uuid.UUID, int] = {}
    revisions_by_trip: dict[uuid.UUID, set[int]] = {}
    last_revision_by_trip: dict[uuid.UUID, int] = {}
    for ref in binding.result_refs:
        kind = kind_map.get(ref.kind.strip().lower())
        if kind is None:
            continue
        parsed = parse_uuid(ref.id)
        if parsed is None:
            continue
        allowed[kind].add(parsed)
        if kind == "trip" and ref.revision is not None:
            revisions_by_trip.setdefault(parsed, set()).add(ref.revision)
            last_revision_by_trip[parsed] = ref.revision
    for trip_id, revisions in revisions_by_trip.items():
        if len(revisions) == 1:
            trip_revisions[trip_id] = next(iter(revisions))
        elif (
            trip_id == active_trip_id
            and active_revision in revisions
            and last_revision_by_trip.get(trip_id) == active_revision
        ):
            # 追加式历史 refs 只有在 focus.active_plan 明确指向最新版本时才绑定当前版本。
            trip_revisions[trip_id] = active_revision
    for position in range(1, 6):
        allowed["passenger"].add(passenger_id_for(position))
    scope_options, allowed_result_set_ids, planning_sets = canvas_scopes(binding)
    allowed["option"].update(scope_options)
    if order_ids:
        allowed["order"].update(order_ids)
    if ticket_ids:
        allowed["ticket"].update(ticket_ids)
    if change_candidate_ids:
        allowed["candidate"].update(change_candidate_ids)
    draft_trip_id = uuid.uuid4()
    allowed["trip"].add(draft_trip_id)
    trip_revisions[draft_trip_id] = 1
    return AgentContext(
        run_id=run_id,
        conversation_id=conversation_id,
        state_revision=binding.revision,
        source_authorization="READ_ONLY_LOCAL",
        confirmation=None,
        allowed_trip_ids=frozenset(allowed["trip"]),
        allowed_order_ids=frozenset(allowed["order"]),
        allowed_ticket_ids=frozenset(allowed["ticket"]),
        allowed_candidate_ids=frozenset(allowed["candidate"]),
        allowed_option_ids=frozenset(allowed["option"]),
        allowed_result_set_ids=allowed_result_set_ids,
        allowed_passenger_ids=frozenset(allowed["passenger"]),
        planning_sets=planning_sets,
        trip_revisions=trip_revisions,
        order_references=dict(order_references or {}),
        ticket_scope=ticket_scope,
        change_candidates=change_candidates,
        allow_write_tools=allow_write_tools,
        knowledge_resolution=knowledge_resolution,
        draft_trip_id=draft_trip_id,
        cancel_event=cancel_event,
        railway_source=railway_source,
        cancel_check=cancel_check,
    )


__all__ = ["build_agent_context"]
