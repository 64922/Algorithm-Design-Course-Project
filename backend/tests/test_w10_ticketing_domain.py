from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from w10_ticketing_support import (
    NOW,
    build_ticketing_env,
    inventory_remaining,
    make_quote,
    mutate_option_evaluation,
    replace_result_set,
    selected_evaluation,
    table_counts,
)

from app.core.config import Settings
from app.planning.enums import OptionVerdict
from app.railway.enums import DataSource
from app.ticketing.errors import (
    BookingRevisionConflict,
    InvalidPassengerError,
    QuoteConditionError,
    ResultSetError,
)
from app.ticketing.models import PendingOperationRecord, Ticket
from app.ticketing.schemas import BookingQuote, PrepareBookingInput
from app.ticketing.service import compute_order_status, prepare_booking


def test_compute_order_status_excludes_changed_and_matches_contract() -> None:
    assert compute_order_status(["ISSUED", "ISSUED"]) == "ISSUED"
    assert compute_order_status(["ISSUED", "REFUNDED"]) == "PARTIALLY_REFUNDED"
    assert compute_order_status(["REFUNDED", "REFUNDED"]) == "REFUNDED"
    assert compute_order_status(["COMPLETED", "COMPLETED"]) == "COMPLETED"
    assert compute_order_status(["REFUNDED", "COMPLETED"]) == "PARTIALLY_REFUNDED"
    assert compute_order_status(["CHANGED", "ISSUED"]) == "ISSUED"
    assert compute_order_status(["CHANGED", "REFUNDED"]) == "REFUNDED"
    assert compute_order_status(["CHANGED", "COMPLETED"]) == "COMPLETED"
    assert compute_order_status(["CHANGED", "REFUNDED", "ISSUED"]) == "PARTIALLY_REFUNDED"


def test_prepare_round_trip_two_passengers_quote_contract_and_pending_record(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        before = table_counts(env.database)
        with env.database.session() as session:
            services_before = {
                (row.service_id, row.seat_type): row.remaining
                for row in session.execute(
                    text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
                ).all()
            }
        quote, conversation_id = make_quote(env)
        assert quote.quote_type == "BOOKING"
        assert quote.status == "PENDING"
        assert quote.plan_id == env.plan.id and quote.revision == env.plan.revision
        assert quote.option_id == env.option_id
        assert [item.display_name for item in quote.passengers] == ["本人", "小王"]
        assert quote.targets == [item.id for item in env.passengers]
        assert len(quote.tickets) == 4
        assert quote.fee_fen == quote.total_amount_fen
        assert quote.total_amount_fen == sum(item.price_fen for item in quote.tickets)
        assert quote.sources == [DataSource.LOCAL_SIMULATED]
        assert quote.impact is not None
        assert quote.impact.ticket_count == 4
        assert quote.impact.passenger_count == 2
        assert quote.impact.online_snapshot_only is False
        assert quote.impact.modifies_online_inventory is False
        assert quote.impact.real_payment is False
        assert len(quote.impact.local_inventory_deductions) == 2
        assert all(
            item.passenger_count == 2 for item in quote.impact.local_inventory_deductions
        )
        assert quote.expires_at == NOW + timedelta(minutes=10)
        assert quote.tickets[0].origin_station_name
        assert quote.tickets[0].train_number
        assert {item.segment_position for item in quote.tickets} == {1, 2}
        assert {item.passenger_id for item in quote.tickets} == {
            item.id for item in env.passengers
        }
        with env.database.session() as session:
            rows = list(session.scalars(select(PendingOperationRecord)))
            assert len(rows) == 1
            row = rows[0]
            assert row.id == quote.operation_id
            assert row.conversation_id == conversation_id
            assert row.type == "BOOKING" and row.status == "PENDING"
            assert row.order_id is None and row.result is None
            assert row.expected_revision == env.plan.revision
            stored = BookingQuote.model_validate(row.quote)
            assert len(stored.tickets) == 4
            assert row.targets == [str(item.id) for item in env.passengers]
            services_after = {
                (row.service_id, row.seat_type): row.remaining
                for row in session.execute(
                    text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
                ).all()
            }
        after = table_counts(env.database)
        assert after["orders"] == before["orders"] == 0
        assert after["tickets"] == before["tickets"] == 0
        assert after["order_events"] == before["order_events"] == 0
        assert after["pending_operations"] == before["pending_operations"] + 1
        assert services_after == services_before
    finally:
        env.close()


def test_new_quote_supersedes_existing_pending_and_single_pending_is_enforced(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        from w10_ticketing_support import create_conversation

        conversation_id = create_conversation(env.database)
        first, _ = make_quote(env, conversation_id=conversation_id)
        second, _ = make_quote(env, conversation_id=conversation_id)
        assert first.operation_id != second.operation_id
        with env.database.session() as session:
            old = session.get(PendingOperationRecord, first.operation_id)
            new = session.get(PendingOperationRecord, second.operation_id)
            assert old is not None and new is not None
            assert old.status == "INVALIDATED"
            assert old.result["reason_code"] == "SUPERSEDED"
            assert old.result["status"] == "INVALIDATED"
            assert new.status == "PENDING"
            pending = session.scalar(
                select(func.count())
                .select_from(PendingOperationRecord)
                .where(
                    PendingOperationRecord.conversation_id == conversation_id,
                    PendingOperationRecord.status == "PENDING",
                )
            )
            assert pending == 1
        other_conversation = create_conversation(env.database, "另一会话")
        third, _ = make_quote(env, conversation_id=other_conversation)
        assert third.operation_id != second.operation_id
    finally:
        env.close()


def test_prepare_validates_revision_passengers_and_result_set_ownership(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        conversation_id = uuid.uuid4()
        with env.database.session() as session:
            with pytest.raises(BookingRevisionConflict) as conflict:
                prepare_booking(
                    session,
                    env.request(revision=9),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=NOW,
                )
            assert conflict.value.latest_revision == 1
            assert conflict.value.code == "REVISION_CONFLICT"
            assert "1" in conflict.value.message

            invalid_passenger = uuid.uuid4()
            with pytest.raises(InvalidPassengerError) as passenger_error:
                prepare_booking(
                    session,
                    env.request(passenger_ids=[env.passengers[0].id, invalid_passenger]),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=NOW,
                )
            assert passenger_error.value.code == "INVALID_PASSENGERS"

            with pytest.raises(ResultSetError) as missing_option:
                prepare_booking(
                    session,
                    env.request(option_id=uuid.uuid4()),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=NOW,
                )
            assert missing_option.value.code == "RESULT_SET_NOT_FOUND"

            with pytest.raises(ResultSetError) as expired:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=env.result_set.expires_at + timedelta(seconds=1),
                )
            assert expired.value.code == "RESULT_SET_EXPIRED"

            with pytest.raises(ResultSetError) as absent:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[],
                    now=NOW,
                )
            assert absent.value.code == "RESULT_SET_NOT_FOUND"

        bad_inputs = [
            {
                "trip_id": str(env.plan.id),
                "revision": 1,
                "option_id": str(env.option_id),
                "passenger_ids": [str(env.passengers[0].id), str(env.passengers[0].id)],
            },
            {
                "trip_id": str(env.plan.id),
                "revision": 1,
                "option_id": str(env.option_id),
                "passenger_ids": [str(uuid.uuid4())] * 6,
            },
            {
                "trip_id": str(env.plan.id),
                "revision": 1,
                "option_id": str(env.option_id),
                "passenger_ids": [str(env.passengers[0].id)],
                "extra": "forbidden",
            },
        ]
        for payload in bad_inputs:
            with pytest.raises(ValidationError):
                PrepareBookingInput.model_validate(payload)
        assert table_counts(env.database)["pending_operations"] == 0
    finally:
        env.close()


def test_prepare_rejects_infeasible_stale_or_unverified_result_set_data(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        conversation_id = uuid.uuid4()
        infeasible = env.planning_result.model_copy(deep=True)
        changed = [
            item.model_copy(update={"verdict": OptionVerdict.CONFLICT})
            if item.option.option_id == env.option_id
            else item
            for item in infeasible.feasible
        ]
        infeasible = infeasible.model_copy(
            update={"feasible": changed, "recommendation": None}
        )
        bad_set = replace_result_set(env, infeasible)
        with env.database.session() as session:
            with pytest.raises(ResultSetError) as error:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[bad_set],
                    now=NOW,
                )
            assert error.value.code == "DATA_UNAVAILABLE"

        unknown_price = mutate_option_evaluation(env, price_fen=None)
        with env.database.session() as session:
            with pytest.raises(QuoteConditionError) as price_error:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[unknown_price],
                    now=NOW,
                )
            assert price_error.value.code == "PRICE_UNAVAILABLE"

        unknown_remaining = mutate_option_evaluation(env, remaining=None)
        with env.database.session() as session:
            with pytest.raises(QuoteConditionError) as remaining_error:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[unknown_remaining],
                    now=NOW,
                )
            assert remaining_error.value.code == "REMAINING_UNKNOWN"

        fake_candidate = mutate_option_evaluation(env, candidate_id=uuid.uuid4())
        with env.database.session() as session:
            with pytest.raises(QuoteConditionError) as data_error:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[fake_candidate],
                    now=NOW,
                )
            assert data_error.value.code == "DATA_UNAVAILABLE"
        assert table_counts(env.database)["pending_operations"] == 0
    finally:
        env.close()


def test_prepare_checks_live_local_inventory_price_remaining_and_capacity(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        conversation_id = uuid.uuid4()
        evaluation = selected_evaluation(env)
        service_id = evaluation.option.segments[0].legs[0].service_snapshot.candidate_id
        seat_type = evaluation.option.segments[0].legs[0].seat_type.value
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET remaining = 1 "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {"service_id": service_id.hex, "seat_type": seat_type},
            )
        with env.database.session() as session:
            with pytest.raises(QuoteConditionError) as insufficient:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=NOW,
                )
            assert insufficient.value.code == "INVENTORY_INSUFFICIENT"
            assert "余量不足" in insufficient.value.message

        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET remaining = 5, price_fen = price_fen + 1 "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {"service_id": service_id.hex, "seat_type": seat_type},
            )
        assert inventory_remaining(env.database, service_id, seat_type) == 5
        with env.database.session() as session:
            with pytest.raises(QuoteConditionError) as price_changed:
                prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[env.result_set],
                    now=NOW,
                )
            assert price_changed.value.code == "DATA_UNAVAILABLE"
        assert table_counts(env.database)["pending_operations"] == 0
    finally:
        env.close()


def test_prepare_subset_single_passenger_and_transfer_ticket_counts(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        quote, _ = make_quote(env, passenger_ids=[env.passengers[1].id])
        assert [item.display_name for item in quote.passengers] == ["小王"]
        assert quote.targets == [env.passengers[1].id]
        assert len(quote.tickets) == 1
        assert quote.tickets[0].passenger_id == env.passengers[1].id
    finally:
        env.close()

    transfer = build_ticketing_env(settings, mode="transfer", passenger_count=2)
    try:
        quote, _ = make_quote(transfer)
        assert len(quote.tickets) == 4
        leg_keys = {(item.segment_position, item.leg_position) for item in quote.tickets}
        assert leg_keys == {(1, 1), (1, 2)}
        assert len(transfer.plan.segments) == 1
        assert quote.impact is not None
        assert len(quote.impact.local_inventory_deductions) == 2
        assert all(
            item.passenger_count == 2 for item in quote.impact.local_inventory_deductions
        )
    finally:
        transfer.close()


def test_prepare_online_source_records_snapshot_only_without_local_inventory(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        from w10_ticketing_support import create_conversation, online_result_set

        online_set = online_result_set(env)
        online_conversation = create_conversation(env.database)
        with env.database.session() as session:
            before_inventory = session.execute(
                text(
                    "SELECT service_id, seat_type, remaining FROM simulated_inventory "
                    "ORDER BY service_id, seat_type"
                )
            ).all()
            quote = prepare_booking(
                session,
                env.request(),
                conversation_id=online_conversation,
                planning_sets=[online_set],
                now=NOW,
            )
            after_inventory = session.execute(
                text(
                    "SELECT service_id, seat_type, remaining FROM simulated_inventory "
                    "ORDER BY service_id, seat_type"
                )
            ).all()
        assert quote.sources == [DataSource.ONLINE_JISU]
        assert quote.impact is not None
        assert quote.impact.online_snapshot_only is True
        assert quote.impact.local_inventory_deductions == []
        assert quote.impact.modifies_online_inventory is False
        assert all(item.source is DataSource.ONLINE_JISU for item in quote.tickets)
        assert after_inventory == before_inventory
        with env.database.session() as session:
            assert session.scalar(select(func.count()).select_from(Ticket)) == 0
            stored = session.get(PendingOperationRecord, quote.operation_id)
            assert stored is not None
            assert BookingQuote.model_validate(stored.quote).sources == [
                DataSource.ONLINE_JISU
            ]
    finally:
        env.close()


def test_replacement_ticket_invariant_requires_same_order_and_passenger(
    settings: Settings,
) -> None:
    from app.ticketing.errors import TicketValidationError
    from app.ticketing.service import confirm_booking, validate_replacement_ticket

    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        quote, _ = make_quote(env)
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        old = result.order.tickets[0]
        with env.database.session() as session:
            validate_replacement_ticket(
                session,
                order_id=old.order_id,
                passenger_id=old.passenger_id,
                replaces_ticket_id=old.ticket_id,
            )
            with pytest.raises(TicketValidationError):
                validate_replacement_ticket(
                    session,
                    order_id=uuid.uuid4(),
                    passenger_id=old.passenger_id,
                    replaces_ticket_id=old.ticket_id,
                )
            with pytest.raises(TicketValidationError):
                validate_replacement_ticket(
                    session,
                    order_id=old.order_id,
                    passenger_id=uuid.uuid4(),
                    replaces_ticket_id=old.ticket_id,
                )
            with pytest.raises(TicketValidationError):
                validate_replacement_ticket(
                    session,
                    order_id=old.order_id,
                    passenger_id=old.passenger_id,
                    replaces_ticket_id=uuid.uuid4(),
                )
    finally:
        env.close()
