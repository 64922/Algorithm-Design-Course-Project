from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from pydantic import ValidationError
from w08_plan_canvas_support import FIXED_NOW, prepare_database
from w09_compare_support import (
    add_data_unavailable,
    local_round_trip,
    mark_option_unverified,
)

from app.planning.modification import PlanConflictError, modify_trip
from app.planning.modification_schemas import PlanChanges, SelectionChange
from app.planning.result_sets import build_result_set
from app.planning.service import PlanningService
from app.trips import service as trips_service
from app.trips.errors import TripRevisionConflict


def _train_numbers(plan, position: int) -> list[str]:
    segment = next(item for item in plan.segments if item.position == position)
    return [
        leg.service_snapshot.train_number
        for leg in sorted(segment.legs, key=lambda item: item.position)
    ]


def _option_trains(option, position: int) -> list[str]:
    segment = next(
        item
        for item in option.evaluation.option.segments
        if item.segment_position == position
    )
    return [
        leg.service_snapshot.train_number
        for leg in sorted(segment.legs, key=lambda item: item.position)
    ]


def test_selection_change_contract_strict_and_normalized() -> None:
    result_set_id = "11111111-1111-1111-1111-111111111111"
    option_id = "22222222-2222-2222-2222-222222222222"
    parsed = PlanChanges.model_validate(
        {"selection": {"result_set_id": result_set_id, "option_id": option_id}}
    )
    assert parsed.selection is not None
    assert parsed.selection.option_id is not None
    assert parsed.normalized()["selection"]["option_id"] == option_id
    repeated = PlanChanges.model_validate(
        {
            "selection": {
                "result_set_id": result_set_id,
                "segment_option_ids": [option_id, option_id],
            }
        }
    )
    assert repeated.selection is not None
    parsed_option = uuid.UUID(option_id)
    assert repeated.selection.segment_option_ids == [parsed_option, parsed_option]
    for bad in (
        {"selection": {"result_set_id": result_set_id}},
        {
            "selection": {
                "result_set_id": result_set_id,
                "option_id": option_id,
                "segment_option_ids": [option_id],
            }
        },
        {
            "selection": {
                "result_set_id": result_set_id,
                "segment_option_ids": [option_id] * 5,
            }
        },
        {
            "selection": {
                "result_set_id": result_set_id,
                "option_id": option_id,
            },
            "title": "混入修改",
        },
        {"selection": None},
    ):
        with pytest.raises(ValidationError):
            PlanChanges.model_validate(bad)
    with pytest.raises(ValidationError):
        SelectionChange.model_validate(
            {
                "result_set_id": result_set_id,
                "option_id": option_id,
                "unknown": 1,
            }
        )


def test_adopt_single_option_updates_revision_canvas_and_snapshot(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        saved, planning, snapshot = local_round_trip(database, budget_fen=200000)
        assert planning.recommendation is not None
        options = planning.recommendation.recommended
        chosen = options[1]
        sets = {str(snapshot.result_set_id): snapshot.model_dump(mode="json")}
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        with database.session() as session:
            result = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=1,
                changes={
                    "selection": {
                        "result_set_id": str(snapshot.result_set_id),
                        "option_id": str(chosen.option_id),
                    }
                },
                planning_service=service,
                planning_sets=sets,
                now=FIXED_NOW,
            )
        assert result.plan.revision == 2
        assert _train_numbers(result.plan, 1) == _option_trains(chosen, 1)
        assert _train_numbers(result.plan, 2) == _option_trains(chosen, 2)
        assert result.affected_segments == [1, 2]
        assert result.result_set_id != snapshot.result_set_id
        assert result.changes["selection"]["option_id"] == str(chosen.option_id)
        assert result.canvas.revision == 2
        assert result.canvas.result_set_id == result.result_set_id
        assert result.canvas.comparison is not None
        comparison = result.canvas.comparison
        assert comparison.plan_id == saved.id
        assert comparison.revision == 2
        assert comparison.result_set_id == result.result_set_id
        assert len(comparison.options) == 3
        assert comparison.adoptable is True
        assert result.planning_result.recommendation is not None
        assert result.planning_result.recommendation.plan_revision == 2
        new_snapshot = build_result_set(
            result.plan, result.planning_result, result.result_set_id
        )
        merged = {**sets, str(new_snapshot.result_set_id): new_snapshot.model_dump(mode="json")}
        with database.session() as session:
            with pytest.raises(PlanConflictError) as stale:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=2,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(options[0].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=merged,
                    now=FIXED_NOW,
                )
            assert "版本不一致" in str(stale.value)
            with pytest.raises(TripRevisionConflict):
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(new_snapshot.result_set_id),
                            "option_id": str(options[0].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=merged,
                    now=FIXED_NOW,
                )
            followup = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=2,
                changes={
                    "budget": {"amount_fen": 180000, "scope": "TRIP_TOTAL"}
                },
                planning_service=service,
                planning_sets=merged,
                now=FIXED_NOW,
            )
            assert followup.plan.revision == 3
            assert _train_numbers(followup.plan, 1) == _option_trains(chosen, 1)
            assert _train_numbers(followup.plan, 2) == _option_trains(chosen, 2)
            assert followup.canvas.comparison is not None
            assert followup.canvas.comparison.revision == 3
            assert followup.planning_result.recommendation is not None
            assert followup.planning_result.recommendation.plan_revision == 3
            assert followup.planning_result.recommendation.recommended
            stored = trips_service.get_trip(session, saved.id)
            assert stored.revision == 3
            assert stored.hard_budget is not None and stored.hard_budget.amount_fen == 180000
    finally:
        database.dispose()


def test_adopt_combination_first_outbound_second_return_and_duplicate_ids(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        saved, planning, snapshot = local_round_trip(database, budget_fen=200000)
        assert planning.recommendation is not None
        options = planning.recommendation.recommended
        first, second = options[0], options[1]
        sets = {str(snapshot.result_set_id): snapshot.model_dump(mode="json")}
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        with database.session() as session:
            result = modify_trip(
                session,
                trip_id=saved.id,
                expected_revision=1,
                changes={
                    "selection": {
                        "result_set_id": str(snapshot.result_set_id),
                        "segment_option_ids": [
                            str(first.option_id),
                            str(second.option_id),
                        ],
                    }
                },
                planning_service=service,
                planning_sets=sets,
                now=FIXED_NOW,
            )
            assert result.plan.revision == 2
            assert _train_numbers(result.plan, 1) == _option_trains(first, 1)
            assert _train_numbers(result.plan, 2) == _option_trains(second, 2)
            expected_total = 0
            for position, option in ((1, first), (2, second)):
                for segment in option.evaluation.option.segments:
                    if segment.segment_position == position:
                        expected_total += sum(
                            (leg.price_fen or 0) for leg in segment.legs
                        ) * 2
            assert result.canvas.total_price_fen == expected_total
            assert result.changes["selection"]["segment_option_ids"] == [
                str(first.option_id),
                str(second.option_id),
            ]
        other, other_planning, other_snapshot = local_round_trip(
            database, budget_fen=200000
        )
        other_options = other_planning.recommendation.recommended
        other_sets = {
            str(other_snapshot.result_set_id): other_snapshot.model_dump(mode="json")
        }
        with database.session() as session:
            with pytest.raises(PlanConflictError) as wrong_count:
                modify_trip(
                    session,
                    trip_id=other.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(other_snapshot.result_set_id),
                            "segment_option_ids": [str(other_options[0].option_id)],
                        }
                    },
                    planning_service=service,
                    planning_sets=other_sets,
                    now=FIXED_NOW,
                )
            assert "数量" in str(wrong_count.value)
        with database.session() as session:
            same = modify_trip(
                session,
                trip_id=other.id,
                expected_revision=1,
                changes={
                    "selection": {
                        "result_set_id": str(other_snapshot.result_set_id),
                        "segment_option_ids": [
                            str(other_options[0].option_id),
                            str(other_options[0].option_id),
                        ],
                    }
                },
                planning_service=service,
                planning_sets=other_sets,
                now=FIXED_NOW,
            )
        assert _train_numbers(same.plan, 1) == _option_trains(other_options[0], 1)
        assert _train_numbers(same.plan, 2) == _option_trains(other_options[0], 2)
    finally:
        database.dispose()


def test_adoption_rejects_budget_expired_data_unavailable_unknown_and_old(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        saved, planning, snapshot = local_round_trip(database, budget_fen=90000)
        assert planning.recommendation is not None
        options = planning.recommendation.recommended
        sets = {str(snapshot.result_set_id): snapshot.model_dump(mode="json")}
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        with database.session() as session:
            with pytest.raises(PlanConflictError) as budget_error:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(options[1].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=sets,
                    now=FIXED_NOW,
                )
            assert "¥100.00" in str(budget_error.value)
            assert "原计划已保留" in str(budget_error.value)
            with pytest.raises(PlanConflictError) as expired:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(options[1].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=sets,
                    now=FIXED_NOW + timedelta(minutes=31),
                )
            assert "过期" in str(expired.value)
            original = trips_service.get_trip(session, saved.id)
            assert original.revision == 1
    finally:
        database.dispose()

    prepare_database(settings)
    database = Database(settings)
    try:
        saved, planning, snapshot = local_round_trip(database, budget_fen=200000)
        assert planning.recommendation is not None
        options = planning.recommendation.recommended
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        failed_planning = add_data_unavailable(snapshot.planning_result)
        failed_snapshot = snapshot.model_copy(update={"planning_result": failed_planning})
        failed_sets = {
            str(failed_snapshot.result_set_id): failed_snapshot.model_dump(mode="json")
        }
        unknown_snapshot = mark_option_unverified(snapshot, 0)
        unknown_sets = {
            str(unknown_snapshot.result_set_id): unknown_snapshot.model_dump(mode="json")
        }
        with database.session() as session:
            with pytest.raises(PlanConflictError) as unavailable:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(options[0].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=failed_sets,
                    now=FIXED_NOW,
                )
            assert "查询失败" in str(unavailable.value)
            assert "禁止采用旧数据" in str(unavailable.value)
            with pytest.raises(PlanConflictError) as unknown:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(options[0].option_id),
                        }
                    },
                    planning_service=service,
                    planning_sets=unknown_sets,
                    now=FIXED_NOW,
                )
            assert "待核实" in str(unknown.value)
            normal_sets = {
                str(snapshot.result_set_id): snapshot.model_dump(mode="json")
            }
            with pytest.raises(PlanConflictError) as wrong_option:
                modify_trip(
                    session,
                    trip_id=saved.id,
                    expected_revision=1,
                    changes={
                        "selection": {
                            "result_set_id": str(snapshot.result_set_id),
                            "option_id": str(uuid.uuid4()),
                        }
                    },
                    planning_service=service,
                    planning_sets=normal_sets,
                    now=FIXED_NOW,
                )
            assert "不属于当前结果集" in str(wrong_option.value)
            stored = trips_service.get_trip(session, saved.id)
            assert stored.revision == 1
    finally:
        database.dispose()
