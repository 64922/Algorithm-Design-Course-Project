from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from app.agent.tool_registry import AgentContext, create_tool_registry
from app.agent.tool_schemas import (
    RecommendTripsData,
    RecommendTripsInput,
    RecommendTripsOutput,
)
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database


def test_recommend_trips_contract_is_strict_and_deduplicates_max_three() -> None:
    assert RecommendTripsInput.model_config.get("extra") == "forbid"
    assert RecommendTripsData.model_config.get("extra") == "forbid"
    assert RecommendTripsOutput.model_config.get("extra") == "forbid"

    result_set_id = uuid.uuid4()
    parsed = RecommendTripsInput(
        result_set_id=result_set_id,
        preferences={"profile": "ECONOMY", "preferred_seat_types": ["SECOND_CLASS"]},
    )
    assert parsed.result_set_id == result_set_id
    assert parsed.preferences is not None
    assert parsed.preferences.profile.value == "ECONOMY"

    with pytest.raises(ValidationError):
        RecommendTripsInput(result_set_id=result_set_id, unknown_field=1)
    with pytest.raises(ValidationError):
        RecommendTripsInput(
            result_set_id=result_set_id,
            preferences={"unknown_preference": 1},
        )
    with pytest.raises(ValidationError):
        RecommendTripsInput(
            result_set_id=result_set_id,
            preferences={
                "preferred_departure_window_start": "09:00",
                "preferred_departure_window_end": "08:00",
            },
        )

    ids = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
    data = RecommendTripsData(
        result_set_id=result_set_id,
        option_ids=ids,
        reasons=["综合推荐：非支配集最高分", "最低价：实际价差 0 元"],
    )
    assert data.option_ids == ids
    assert data.recommendation is None
    with pytest.raises(ValidationError):
        RecommendTripsData(result_set_id=result_set_id, option_ids=[uuid.uuid4()] * 2)
    with pytest.raises(ValidationError):
        RecommendTripsData(
            result_set_id=result_set_id,
            option_ids=[uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()],
        )
    with pytest.raises(ValidationError):
        RecommendTripsData(
            result_set_id=result_set_id,
            option_ids=ids,
            unknown_field="x",
        )


def test_recommend_trips_stays_unavailable_until_result_set_binding_is_confirmed(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        registry = create_tool_registry(database, settings=settings)
        spec = registry.spec("recommend_trips")
        assert spec is not None
        assert spec.input_model is RecommendTripsInput
        assert spec.output_model is RecommendTripsOutput
        assert spec.available is False
        assert spec.handler is None
        assert spec.unavailable_reason
        # 未交付前不得伪造成功；服务端上下文也没有被偷换成可绕过授权的状态。
        context = AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4())
        assert not hasattr(context, "result_set_ids")
    finally:
        database.dispose()
