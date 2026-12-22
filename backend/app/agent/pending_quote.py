"""待确认报价摘要的共享构造：工作记忆与确认阶段视图共用同一键集与口径。"""

from __future__ import annotations

from typing import Any

from app.ticketing.common import PendingSnapshot
from app.ticketing.schemas import QuoteData


def _ticket_sources(tickets: Any) -> list[str]:
    sources: list[str] = []
    if isinstance(tickets, list):
        for item in tickets:
            if isinstance(item, dict) and isinstance(item.get("source"), str):
                if item["source"] not in sources:
                    sources.append(item["source"])
    return sources


def _ticket_segment_positions(tickets: Any) -> list[int]:
    if not isinstance(tickets, list):
        return []
    positions: set[int] = set()
    for item in tickets:
        if isinstance(item, dict):
            position = item.get("segment_position")
            if isinstance(position, int) and not isinstance(position, bool):
                positions.add(position)
    return sorted(positions)


def _summary(
    *,
    quote_type: str,
    status: str,
    fee_fen: Any,
    total_amount_fen: Any,
    plan_id: Any,
    revision: Any,
    option_id: Any,
    ticket_count: int | None,
    passenger_count: int | None,
    sources: list[str],
    segment_positions: list[int],
    impact_summary: Any,
    order_id: Any,
    order_number: Any,
    fee_rule_version: Any,
    fee_rule_source: Any,
    difference_fen: Any = None,
    change_fee_fen: Any = None,
    difference_refund_fee_fen: Any = None,
    difference_fee_rule_version: Any = None,
    difference_fee_rule_source: Any = None,
) -> dict[str, Any]:
    summary = {
        "quote_type": quote_type,
        "fee_fen": fee_fen,
        "total_amount_fen": total_amount_fen,
        "difference_fen": difference_fen,
        "status": status,
        "plan_id": plan_id,
        "revision": revision,
        "option_id": option_id,
        "ticket_count": ticket_count,
        "passenger_count": passenger_count,
        "sources": sources,
        "segment_positions": segment_positions,
        "impact_summary": impact_summary,
        "order_id": order_id,
        "order_number": order_number,
        "fee_rule_version": fee_rule_version,
        "fee_rule_source": fee_rule_source,
    }
    if quote_type == "CHANGE":
        summary.update(
            {
                "change_fee_fen": change_fee_fen,
                "difference_refund_fee_fen": difference_refund_fee_fen,
                "difference_fee_rule_version": difference_fee_rule_version,
                "difference_fee_rule_source": difference_fee_rule_source,
            }
        )
    return summary


def pending_summary_from_quote_data(quote: QuoteData) -> dict[str, Any]:
    tickets = [item.model_dump(mode="json") for item in quote.tickets]
    sources = [source.value for source in quote.sources] or _ticket_sources(tickets)
    segment_positions = (
        list(quote.segment_positions)
        if quote.segment_positions
        else _ticket_segment_positions(tickets)
    )
    impact_summary = quote.impact.summary if quote.impact is not None else None
    if quote.quote_type in {"REFUND", "CHANGE"}:
        change_impact = (
            quote.change_impact.summary if quote.change_impact is not None else None
        )
        is_change = quote.quote_type == "CHANGE"
        return _summary(
            quote_type=quote.quote_type,
            status=quote.status,
            fee_fen=quote.fee_fen,
            total_amount_fen=quote.total_amount_fen,
            plan_id=None,
            revision=None,
            option_id=None,
            ticket_count=len(quote.tickets),
            passenger_count=len(quote.passengers),
            sources=sources,
            segment_positions=segment_positions,
            impact_summary=change_impact or impact_summary,
            order_id=str(quote.order_id) if quote.order_id is not None else None,
            order_number=quote.order_number,
            fee_rule_version=quote.fee_rule_version,
            fee_rule_source=quote.fee_rule_source,
            difference_fen=quote.difference_fen,
            change_fee_fen=quote.change_fee_fen if is_change else None,
            difference_refund_fee_fen=(
                quote.difference_refund_fee_fen if is_change else None
            ),
            difference_fee_rule_version=(
                quote.difference_fee_rule_version if is_change else None
            ),
            difference_fee_rule_source=(
                quote.difference_fee_rule_source if is_change else None
            ),
        )
    return _summary(
        quote_type=quote.quote_type,
        status=quote.status,
        fee_fen=quote.fee_fen,
        total_amount_fen=quote.total_amount_fen,
        plan_id=str(quote.plan_id) if quote.plan_id is not None else None,
        revision=quote.revision,
        option_id=str(quote.option_id) if quote.option_id is not None else None,
        ticket_count=len(quote.tickets),
        passenger_count=len(quote.passengers),
        sources=sources,
        segment_positions=segment_positions,
        impact_summary=impact_summary,
        order_id=str(quote.order_id) if quote.order_id is not None else None,
        order_number=quote.order_number,
        fee_rule_version=quote.fee_rule_version,
        fee_rule_source=quote.fee_rule_source,
    )


def pending_summary_from_snapshot(snapshot: PendingSnapshot) -> dict[str, Any]:
    quote = snapshot.quote
    tickets = quote.get("tickets")
    passengers = quote.get("passengers")
    impact = quote.get("impact")
    sources = quote.get("sources")
    source_list = (
        [item for item in sources if isinstance(item, str)]
        if isinstance(sources, list)
        else _ticket_sources(tickets)
    )
    raw_positions = quote.get("segment_positions")
    if isinstance(raw_positions, list):
        segment_positions = [
            item for item in raw_positions if isinstance(item, int) and not isinstance(item, bool)
        ]
    else:
        derived_positions = _ticket_segment_positions(tickets)
        if snapshot.type in {"REFUND", "CHANGE"} and isinstance(impact, dict):
            impact_positions = impact.get("segment_positions")
            segment_positions = (
                [item for item in impact_positions if isinstance(item, int)]
                if isinstance(impact_positions, list)
                else derived_positions
            )
        else:
            segment_positions = derived_positions
    impact_summary = impact.get("summary") if isinstance(impact, dict) else None
    ticket_count = len(tickets) if isinstance(tickets, list) else None
    passenger_count = len(passengers) if isinstance(passengers, list) else None
    if snapshot.type == "REFUND":
        return _summary(
            quote_type="REFUND",
            status=snapshot.status,
            fee_fen=quote.get("total_fee_fen"),
            total_amount_fen=quote.get("total_refund_fen"),
            plan_id=None,
            revision=None,
            option_id=None,
            ticket_count=ticket_count,
            passenger_count=passenger_count,
            sources=source_list or _ticket_sources(tickets),
            segment_positions=segment_positions,
            impact_summary=impact_summary,
            order_id=quote.get("order_id"),
            order_number=quote.get("order_number"),
            fee_rule_version=quote.get("rule_version"),
            fee_rule_source=quote.get("rule_source"),
        )
    if snapshot.type == "CHANGE":
        settlement_raw = quote.get("total_settlement_fen")
        settlement = (
            settlement_raw
            if isinstance(settlement_raw, int) and not isinstance(settlement_raw, bool)
            else None
        )
        return _summary(
            quote_type="CHANGE",
            status=snapshot.status,
            fee_fen=quote.get("total_fee_fen"),
            total_amount_fen=abs(settlement) if settlement is not None else None,
            plan_id=None,
            revision=None,
            option_id=None,
            ticket_count=ticket_count,
            passenger_count=passenger_count,
            sources=source_list or _ticket_sources(tickets),
            segment_positions=segment_positions,
            impact_summary=impact_summary,
            order_id=quote.get("order_id"),
            order_number=quote.get("order_number"),
            fee_rule_version=quote.get("rule_version"),
            fee_rule_source=quote.get("rule_source"),
            difference_fen=settlement,
            change_fee_fen=quote.get("total_change_fee_fen"),
            difference_refund_fee_fen=quote.get("total_difference_refund_fee_fen"),
            difference_fee_rule_version=quote.get("difference_fee_rule_version"),
            difference_fee_rule_source=quote.get("difference_fee_rule_source"),
        )
    return _summary(
        quote_type=snapshot.type,
        status=snapshot.status,
        fee_fen=quote.get("fee_fen", quote.get("total_amount_fen")),
        total_amount_fen=quote.get("total_amount_fen"),
        plan_id=quote.get("plan_id"),
        revision=quote.get("revision"),
        option_id=quote.get("option_id"),
        ticket_count=ticket_count,
        passenger_count=passenger_count,
        sources=source_list or _ticket_sources(tickets),
        segment_positions=segment_positions,
        impact_summary=impact_summary,
        order_id=quote.get("order_id"),
        order_number=quote.get("order_number"),
        fee_rule_version=quote.get("fee_rule_version"),
        fee_rule_source=quote.get("fee_rule_source"),
        difference_fen=quote.get("difference_fen"),
    )


__all__ = [
    "pending_summary_from_quote_data",
    "pending_summary_from_snapshot",
]
