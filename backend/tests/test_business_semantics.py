from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.nlp.labels import BusinessIntent, SupervisorIntentLabel
from app.nlp.local_model import LocalEntity, LocalPrediction
from app.nlp.schemas import BudgetValue, LocationValue, TimeWindowValue
from app.nlp.service import SemanticService

SESSION_TIME = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


class FakeLocalPredictor:
    def __init__(
        self,
        labels: tuple[str, ...] = ("INFORM_CONSTRAINT",),
        *,
        probabilities: dict[str, float] | None = None,
        entities: tuple[LocalEntity, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.labels = labels
        self.probabilities = probabilities or {label: 0.9 for label in labels}
        self.entities = entities
        self.error = error
        self.calls = 0

    def predict(self, text: str) -> LocalPrediction:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return LocalPrediction(
            intent_labels=tuple(self.labels),
            probabilities={
                "INFORM_CONSTRAINT": 0.01,
                "REQUEST_TRAIN": 0.01,
                "REQUEST_PRICE": 0.01,
                "REQUEST_DEPARTURE_TIME": 0.01,
                "REQUEST_ARRIVAL_TIME": 0.01,
                "REQUEST_DURATION": 0.01,
                "GREETING": 0.01,
                "GENERAL": 0.01,
                **self.probabilities,
            },
            thresholds={
                "INFORM_CONSTRAINT": 0.65,
                "REQUEST_TRAIN": 0.65,
                "REQUEST_PRICE": 0.85,
                "REQUEST_DEPARTURE_TIME": 0.50,
                "REQUEST_ARRIVAL_TIME": 0.50,
                "REQUEST_DURATION": 0.20,
                "GREETING": 0.50,
                "GENERAL": 0.25,
            },
            entities=self.entities,
            input_token_count=12,
        )


def _service(
    predictor: FakeLocalPredictor | None = None,
    *,
    assistant: Any = None,
) -> SemanticService:
    return SemanticService(
        local_predictor=predictor or FakeLocalPredictor(),
        assist_parser=assistant,
    )


def parse(
    text: str,
    *,
    predictor: FakeLocalPredictor | None = None,
    assistant: Any = None,
    revision: int = 1,
    session_time: datetime = SESSION_TIME,
) -> Any:
    return asyncio.run(
        _service(predictor, assistant=assistant).parse(
            text,
            session_time=session_time,
            revision=revision,
        )
    )


def field_map(result: Any) -> dict[str, Any]:
    return {update.field: update for update in result.state_updates}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("明天从武汉到上海的高铁票有哪些", BusinessIntent.SEARCH_TRAIN),
        ("查询G123的经停站详情", BusinessIntent.QUERY_TRAIN_DETAIL),
        ("帮我规划周末从武汉到上海的往返行程", BusinessIntent.PLAN_TRIP),
        ("把计划返程改到下周一", BusinessIntent.MODIFY_TRIP),
        ("比较一下这两套方案哪个便宜", BusinessIntent.COMPARE_OPTIONS),
        ("推荐一下哪个方案最好", BusinessIntent.RECOMMEND_OPTION),
        ("保存当前计划", BusinessIntent.SAVE_TRIP),
        ("查看我的已保存计划", BusinessIntent.LIST_TRIPS),
        ("打开第二个计划看看详情", BusinessIntent.LOAD_TRIP),
        ("把计划重命名为周末游", BusinessIntent.RENAME_TRIP),
        ("复制这个计划", BusinessIntent.COPY_TRIP),
        ("删除这个计划", BusinessIntent.DELETE_TRIP),
        ("帮我买明天武汉到上海的二等座票", BusinessIntent.BOOK_TICKET),
        ("查看我的订单状态", BusinessIntent.QUERY_ORDER),
        ("申请改签小王的返程票", BusinessIntent.CHANGE_TICKET),
        ("申请退票，退掉小王的去程票", BusinessIntent.REFUND_TICKET),
        ("如果退了小王的返程票要扣多少手续费", BusinessIntent.ESTIMATE_FEE),
        ("高铁上能带自行车吗", BusinessIntent.QUERY_POLICY),
        ("确认，就按这个办", BusinessIntent.CONFIRM),
        ("算了，取消这个待办", BusinessIntent.CANCEL),
        ("继续刚才的查询", BusinessIntent.RESUME_TASK),
        ("你好，谢谢你", BusinessIntent.GENERAL_CHAT),
        ("帮我写一段Python代码", BusinessIntent.OUT_OF_SCOPE),
    ],
)
def test_business_intents_cover_documented_table(text: str, expected: BusinessIntent) -> None:
    result = parse(text)
    assert expected in result.business_intents


def test_business_intent_enum_is_separate_from_supervisor_labels() -> None:
    assert len(BusinessIntent) == 23
    assert len(SupervisorIntentLabel) == 8
    assert {item.value for item in BusinessIntent}.isdisjoint(
        {item.value for item in SupervisorIntentLabel}
    )
    result = parse("二等座多少钱", predictor=FakeLocalPredictor(("REQUEST_PRICE",)))
    assert result.business_intents == [BusinessIntent.SEARCH_TRAIN]
    assert result.supervisor.labels == [SupervisorIntentLabel.REQUEST_PRICE]
    assert result.supervisor.labels != [BusinessIntent.SEARCH_TRAIN]


def test_second_class_price_question_normalizes_fare_request_and_missing_fields() -> None:
    text = "二等座多少钱"
    predictor = FakeLocalPredictor(
        ("REQUEST_PRICE",),
        probabilities={"REQUEST_PRICE": 0.99},
    )
    result = parse(text, predictor=predictor)
    assert result.business_intents == [BusinessIntent.SEARCH_TRAIN]
    updates = field_map(result)
    assert updates["seat_type"].value == "SECOND_CLASS"
    assert updates["seat_type"].raw_text == "二等座"
    assert updates["seat_type"].start == 0
    assert updates["seat_type"].end == 3
    assert text[updates["seat_type"].start : updates["seat_type"].end] == "二等座"
    assert updates["requested_attributes"].value == ["PRICE"]
    assert "seat_type" not in result.missing_fields
    assert result.missing_fields == ["origin", "destination", "departure_date"]
    assert result.next_question_fields == ["origin"]
    assert result.applied is True
    assert result.authorized is False
    assert result.requires_backend_validation is True


def test_budget_total_and_per_person_are_distinguished() -> None:
    total = parse("帮我规划两个人往返上海的行程，两个人一共一千五")
    total_budget = field_map(total)["budget"].value
    assert isinstance(total_budget, BudgetValue)
    assert total_budget.spoken_amount_fen == 150000
    assert total_budget.basis == "TOTAL"
    assert total_budget.total_fen == 150000
    assert total_budget.scope == "FULL_TRIP"
    assert total_budget.constraint == "UNKNOWN"

    per_person = parse("帮我规划两个人往返上海的行程，每人一千五")
    pp_budget = field_map(per_person)["budget"].value
    assert isinstance(pp_budget, BudgetValue)
    assert pp_budget.spoken_amount_fen == 150000
    assert pp_budget.basis == "PER_PERSON"
    assert pp_budget.per_person_fen == 150000
    assert pp_budget.total_fen == 300000

    hard_cap = parse("规划两个人去上海，总预算最多一千五")
    hard_value = field_map(hard_cap)["budget"].value
    assert isinstance(hard_value, BudgetValue)
    assert hard_value.constraint == "HARD_CAP"
    assert hard_value.basis == "TOTAL"
    assert hard_value.total_fen == 150000


def test_location_city_station_and_time_relative_date_normalization() -> None:
    result = parse("从汉口到上海虹桥，明天下午出发，高铁二等座")
    updates = field_map(result)
    origin = updates["origin"].value
    destination = updates["destination"].value
    assert isinstance(origin, LocationValue)
    assert origin.kind == "STATION" and origin.name == "汉口" and origin.station_code == "HKN"
    assert origin.city == "武汉"
    assert isinstance(destination, LocationValue)
    assert destination.kind == "STATION"
    assert destination.name == "上海虹桥" and destination.station_code == "AOH"
    assert destination.city == "上海"
    assert updates["departure_date"].value == "2026-12-21"
    assert updates["departure_date"].raw_text == "明天"
    window = updates["departure_time_window"].value
    assert isinstance(window, TimeWindowValue)
    assert window.after == "12:00" and window.before == "18:00"
    assert updates["train_type"].value == "G"
    assert updates["seat_type"].value == "SECOND_CLASS"

    city = field_map(parse("从武汉到上海"))["origin"].value
    assert isinstance(city, LocationValue)
    assert city.kind == "CITY" and city.city == "武汉" and city.station_code is None
    assert len(city.candidates) == 3


@pytest.mark.parametrize(
    ("text", "expected_date"),
    [
        ("今天从武汉到上海", "2026-12-20"),
        ("明天从武汉到上海", "2026-12-21"),
        ("后天从武汉到上海", "2026-12-22"),
        ("下周一从武汉到上海", "2026-12-21"),
        ("下周三从武汉到上海", "2026-12-23"),
        ("12月25日从武汉到上海", "2026-12-25"),
        ("2026年12月25日从武汉到上海", "2026-12-25"),
        ("周末从武汉到上海", "2026-12-26"),
    ],
)
def test_relative_dates_use_session_timestamp_and_shanghai_timezone(
    text: str, expected_date: str
) -> None:
    assert field_map(parse(text))["departure_date"].value == expected_date


def test_time_bound_expressions_and_arrival_direction() -> None:
    after = field_map(parse("明天九点以后从武汉到上海"))["departure_time_window"].value
    assert isinstance(after, TimeWindowValue)
    assert after.after == "09:00" and after.before is None
    assert "09:00" == after.after

    arrival = parse("从武汉到上海，12点前到")
    arrival_window = field_map(arrival)["arrival_time_window"].value
    assert isinstance(arrival_window, TimeWindowValue)
    assert arrival_window.before == "12:00" and arrival_window.after is None
    assert field_map(arrival)["arrival_time_window"].raw_text == "12点前到"


def test_chinese_passenger_counts_and_overflow_conflict() -> None:
    for text, count in [
        ("两个人从武汉到上海", 2),
        ("俩人从武汉到上海", 2),
        ("一家三口从武汉到上海", 3),
        ("4个人从武汉到上海", 4),
        ("五位乘客从武汉到上海", 5),
    ]:
        assert field_map(parse(text))["passenger_count"].value == count

    overflow = parse("六个人从武汉到上海，明天出发")
    assert overflow.applied is False
    assert overflow.state_updates == []
    assert any(conflict.code == "PASSENGER_COUNT_INVALID" for conflict in overflow.conflicts)
    assert any("5" in conflict.message for conflict in overflow.conflicts)


def test_conflicts_do_not_produce_writable_updates() -> None:
    same_city = parse("从武汉到武汉，明天的车票")
    assert same_city.applied is False
    assert same_city.state_updates == []
    assert any(conflict.code == "ORIGIN_DESTINATION_SAME" for conflict in same_city.conflicts)

    past = parse("查一下昨天从武汉到上海的车票")
    assert past.applied is False
    assert past.state_updates == []
    assert any(conflict.code == "DATE_IN_PAST" for conflict in past.conflicts)

    contradictory = parse("明天九点以后八点前从武汉到上海")
    assert contradictory.applied is False
    assert contradictory.state_updates == []
    assert any(conflict.code == "TIME_WINDOW_CONFLICT" for conflict in contradictory.conflicts)


def test_modify_plan_is_not_change_ticket_and_ambiguous_target_requires_clarification() -> None:
    modify = parse("把计划返程改到下周一")
    assert BusinessIntent.MODIFY_TRIP in modify.business_intents
    assert BusinessIntent.CHANGE_TICKET not in modify.business_intents

    ambiguous = parse("只改小王的返程")
    assert ambiguous.business_intents == [BusinessIntent.MODIFY_TRIP]
    assert BusinessIntent.CHANGE_TICKET not in ambiguous.business_intents
    assert ambiguous.applied is False
    assert ambiguous.state_updates == []
    assert any(conflict.code == "TARGET_AMBIGUOUS" for conflict in ambiguous.conflicts)


def test_estimate_refund_confirm_cancel_stay_distinct() -> None:
    estimate = parse("如果退了小王的返程票要扣多少")
    assert estimate.business_intents == [BusinessIntent.ESTIMATE_FEE]
    estimate_fields = field_map(estimate)
    assert estimate_fields["fee_action"].value == "REFUND"
    assert estimate_fields["target_passenger"].value == "小王"
    assert estimate_fields["target_segment"].value == "RETURN"

    refund = parse("申请退票小王的去程")
    assert refund.business_intents == [BusinessIntent.REFUND_TICKET]
    assert BusinessIntent.ESTIMATE_FEE not in refund.business_intents
    refund_fields = field_map(refund)
    assert refund_fields["target_passenger"].value == "小王"
    assert refund_fields["target_segment"].value == "OUTBOUND"

    change = parse("申请改签小王的返程")
    assert change.business_intents == [BusinessIntent.CHANGE_TICKET]
    assert field_map(change)["target_segment"].value == "RETURN"

    confirm = parse("确认，就按这个办")
    assert confirm.business_intents == [BusinessIntent.CONFIRM]
    assert confirm.authorized is False
    assert confirm.requires_backend_validation is True

    overridden = parse("确认，不过换成周一")
    assert BusinessIntent.MODIFY_TRIP in overridden.business_intents
    assert BusinessIntent.CONFIRM not in overridden.business_intents
    assert overridden.confirmation_invalidated is True

    cancel = parse("取消当前待办")
    assert cancel.business_intents == [BusinessIntent.CANCEL]
    assert BusinessIntent.REFUND_TICKET not in cancel.business_intents


def test_updates_preserve_text_source_target_and_revision() -> None:
    text = "明天从汉口到上海虹桥，两个人，二等座"
    result = parse(text, revision=7)
    assert result.raw_text == text
    assert result.conversation_revision == 7
    updates = field_map(result)
    for name in ("origin", "destination", "departure_date", "passenger_count", "seat_type"):
        update = updates[name]
        assert update.revision == 7
        assert update.source == "USER_EXPLICIT"
        assert update.start is not None and update.end is not None
        assert text[update.start : update.end] == update.raw_text
        assert update.target.kind in {"PLAN", "GLOBAL"}
    assert updates["origin"].target.kind == "PLAN"


def test_departure_and_return_dates_are_distinguished_and_validated() -> None:
    round_trip = field_map(parse("明天去上海，后天返程"))
    assert round_trip["departure_date"].value == "2026-12-21"
    assert round_trip["return_date"].value == "2026-12-22"

    modify = field_map(parse("把计划返程改到下周一"))
    assert modify["return_date"].value == "2026-12-21"
    assert "departure_date" not in modify

    invalid = parse("后天去上海，明天返程")
    assert invalid.applied is False
    assert invalid.state_updates == []
    assert any(conflict.code == "RETURN_BEFORE_DEPARTURE" for conflict in invalid.conflicts)


def test_refund_and_estimate_keep_transaction_objects_and_confirmation_boundary() -> None:
    refund = parse("申请退票小王的去程", revision=4)
    updates = field_map(refund)
    assert refund.requires_user_confirmation is True
    assert refund.authorized is False
    assert updates["target_passenger"].revision == 4
    assert updates["target_passenger"].target.kind == "PASSENGER"
    assert updates["target_passenger"].target.passenger == "小王"
    assert updates["target_passenger"].target.segment == "OUTBOUND"
    assert updates["target_segment"].target.kind == "SEGMENT"
    assert updates["target_segment"].target.segment == "OUTBOUND"
    assert updates["target_segment"].raw_text == "去程"

    estimate = parse("如果退了小王的返程票要扣多少")
    assert estimate.requires_user_confirmation is False
    assert estimate.authorized is False
    assert field_map(estimate)["fee_action"].target.kind == "ORDER"


def test_complex_reference_emits_reference_updates_without_fabricating_choice() -> None:
    result = parse("第一套去程配第三套返程，能带自行车吗")
    assert BusinessIntent.QUERY_POLICY in result.business_intents
    references = [update for update in result.state_updates if update.op == "REFERENCE"]
    assert {(update.field, update.value) for update in references} >= {
        ("outbound_option", "1"),
        ("return_option", "3"),
    }
    assert all(update.field not in {"origin", "destination"} for update in references)
    assert field_map(result)["policy_topic"].value == "BICYCLE"
