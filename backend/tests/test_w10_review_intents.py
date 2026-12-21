from __future__ import annotations

import uuid
from typing import Any

import pytest
from test_business_semantics import parse as parse_text

from app.agent.booking_intent import build_booking_task
from app.agent.state_stage import ConversationBinding
from app.nlp.intent_rules import detect_intents
from app.nlp.labels import BusinessIntent


@pytest.mark.parametrize(
    "text",
    [
        "确认订单状态",
        "查看确认订单详情",
        "确认订单",
        "查看我的订单",
        "查看已退票的订单",
    ],
)
def test_order_queries_never_become_confirm_or_booking(text: str) -> None:
    intents, _, invalidated = detect_intents(text)
    assert BusinessIntent.QUERY_ORDER in intents
    assert BusinessIntent.CONFIRM not in intents
    assert BusinessIntent.BOOK_TICKET not in intents
    assert invalidated is False


@pytest.mark.parametrize(
    ("text", "expected_present", "expected_absent"),
    [
        ("确认模拟购票", [BusinessIntent.CONFIRM], [BusinessIntent.QUERY_ORDER]),
        ("确认，就按这个办", [BusinessIntent.CONFIRM], [BusinessIntent.QUERY_ORDER]),
        (
            "确认，不过换成周一",
            [BusinessIntent.MODIFY_TRIP],
            [BusinessIntent.CONFIRM],
        ),
        ("只买去程", [BusinessIntent.BOOK_TICKET], [BusinessIntent.CONFIRM]),
        ("只买返程", [BusinessIntent.BOOK_TICKET], [BusinessIntent.CONFIRM]),
        ("买第2段", [BusinessIntent.BOOK_TICKET], [BusinessIntent.CONFIRM]),
        ("所有人的票", [BusinessIntent.BOOK_TICKET], [BusinessIntent.CONFIRM]),
    ],
)
def test_confirmation_and_segment_booking_semantics_preserved(
    text: str,
    expected_present: list[BusinessIntent],
    expected_absent: list[BusinessIntent],
) -> None:
    intents, _, _ = detect_intents(text)
    for item in expected_present:
        assert item in intents, (text, intents)
    for item in expected_absent:
        assert item not in intents, (text, intents)


@pytest.mark.parametrize(
    "text",
    ["先不买票", "不要买票", "不买票", "别订票", "暂时不买票", "不需要买票"],
)
def test_negative_booking_is_cancel_not_book(text: str) -> None:
    intents, _, _ = detect_intents(text)
    assert BusinessIntent.BOOK_TICKET not in intents
    assert intents == [BusinessIntent.CANCEL]


class _Registry:
    def is_available(self, name: str) -> bool:
        return name == "prepare_booking"


def _canvas(names: tuple[str, str] = ("本人", "小王")) -> dict[str, Any]:
    return {
        "plan_id": "11111111-1111-1111-1111-111111111111",
        "revision": 2,
        "trip_type": "ROUND_TRIP",
        "passengers": [
            {"id": "22222222-2222-2222-2222-222222222222", "display_name": names[0], "position": 1},
            {"id": "33333333-3333-3333-3333-333333333333", "display_name": names[1], "position": 2},
        ],
        "selected_option_id": "44444444-4444-4444-4444-444444444444",
        "recommended_option_ids": ["44444444-4444-4444-4444-444444444444"],
        "segments": [
            {
                "position": 1,
                "origin": {"city": "武汉", "station_name": None},
                "destination": {"city": "上海", "station_name": "上海虹桥"},
            },
            {
                "position": 2,
                "origin": {"city": "上海", "station_name": "上海虹桥"},
                "destination": {"city": "武汉", "station_name": "武汉"},
            },
        ],
    }


def _binding(canvas: dict[str, Any]) -> ConversationBinding:
    return ConversationBinding(
        revision=1,
        focus={
            "active_plan": {"trip_id": canvas["plan_id"], "revision": canvas["revision"]},
            "last_canvas": canvas,
        },
        result_refs=[],
    )


def _booking(raw_text: str, canvas: dict[str, Any] | None = None):  # type: ignore[no-untyped-def]
    selected = canvas or _canvas()
    parsed = parse_text(raw_text)
    return build_booking_task(parsed, {}, _binding(selected), _Registry())


def test_passenger_reference_resolution_self_names_and_unknown() -> None:
    self_only = _booking("只给我买票")
    assert self_only is not None
    assert self_only.params["passenger_ids"] == [
        "22222222-2222-2222-2222-222222222222"
    ]
    self_and_wang = _booking("给我和小王买票")
    assert self_and_wang is not None
    assert self_and_wang.params["passenger_ids"] == [
        "22222222-2222-2222-2222-222222222222",
        "33333333-3333-3333-3333-333333333333",
    ]
    wang_only = _booking("只买小王的票")
    assert wang_only is not None
    assert wang_only.params["passenger_ids"] == [
        "33333333-3333-3333-3333-333333333333"
    ]
    for content in ("给小王和小李买", "给小赵买票", "只买小赵的票"):
        assert _booking(content) is None
    everyone = _booking("所有人的票")
    assert everyone is not None and len(everyone.params["passenger_ids"]) == 2
    default_all = _booking("按这个方案买往返车票")
    assert default_all is not None and len(default_all.params["passenger_ids"]) == 2
    assert "segment_positions" not in default_all.params
    renamed = _canvas(("张三", "小王"))
    renamed_self = _booking("只给我买票", renamed)
    assert renamed_self is not None
    assert renamed_self.params["passenger_ids"] == [
        "22222222-2222-2222-2222-222222222222"
    ]
    assert _booking("买一个人的票") is None
    assert _booking("买两个人的票") is not None


def test_segment_selection_parsing_and_ambiguity() -> None:
    cases: list[tuple[str, list[int] | None]] = [
        ("只买去程", [1]),
        ("只买去程的票", [1]),
        ("只买返程", [2]),
        ("只买第2段的票", [2]),
        ("只买上海到武汉的票", [2]),
        ("只买武汉到上海的票", [1]),
    ]
    for text, expected in cases:
        task = _booking(text)
        assert task is not None, text
        assert task.params.get("segment_positions") == expected, text
    combined = _booking("只给小王买票只买去程")
    assert combined is not None
    assert combined.params["passenger_ids"] == ["33333333-3333-3333-3333-333333333333"]
    assert combined.params["segment_positions"] == [1]
    for text in ("只买第3段的票", "只买北京到广州的票", "只买中间那段"):
        assert _booking(text) is None, text
    default_all = _booking("按这个方案买往返车票")
    assert default_all is not None and "segment_positions" not in default_all.params
    assert uuid.UUID(default_all.params["trip_id"])
