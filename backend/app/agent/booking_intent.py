"""确定性购票规划：基于当前绑定计划、画布选中方案、所选乘车人与行程段生成 prepare_booking。"""

from __future__ import annotations

import re
import uuid
from typing import Any, cast

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_schemas import PrepareBookingInput
from app.agent.trip_plan_fields import _active_plan_ref
from app.nlp.schemas import ParseResult

_CN_DIGITS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_ORDINAL_RE = re.compile(r"第(?P<n>[一二两三四五六七八九十\d]+)(?:段|程|个行程段)")
_DIRECTION_RE = re.compile(r"去程|返程|回程")
_ALL_PASSENGERS_RE = re.compile(r"所有人|全部人|全员|大家|每个人|全部乘客")
_SELF_NAME_RE = re.compile(r"本人|我自己|自己")
_RECIPIENT_RE = re.compile(
    r"(?:只|仅)?(?:给|为)(?P<who>[^，。,.；;！!？?]{1,30}?)(?:买|订|购|预订|预定|出票)"
)
_HELP_RECIPIENT_RE = re.compile(
    r"(?:只|仅)?帮(?P<who>[^，。,.；;！!？?]{1,30}?)(?:买|订|购|预订|预定|出票)"
)
_TICKET_RECIPIENT_RE = re.compile(
    r"(?:只|仅)?(?:买|订|购|预订|预定)(?P<who>[^，。,.；;！!？?]{1,30}?)的票"
)
_PERSON_SPLIT_RE = re.compile(r"和|与|跟|、|及|还有|以及|,|，|\s+")
_COUNT_PHRASE_RE = re.compile(
    r"^(?:[一二两三四五\d]+(?:个)?[人位名]|[一二两三四五\d]+张(?:车)?票|往返|单程|去程|返程|回程)$"
)
_SEGMENT_PHRASE_RE = re.compile(
    r"^(?:第[一二两三四五六七八九十\d]+(?:段|程|个行程段)|去程|返程|回程|单程|往返|"
    r".*(?:段|程|区间|到|至).*)$"
)
_INVALID_SEGMENTS = object()
_ONLY_BUY_RE = re.compile(r"(?:只|仅)(?:买|订|购|预订|预定|出票)")
_SEGMENT_WORD_RE = re.compile(r"段|程|区间")
_OD_BUY_RE = re.compile(
    r"(?:买|订|购)[^，。,.；;！!？?]{0,10}?(?:到|至)"
    r"[^，。,.；;！!？?]{1,10}?(?:的)?(?:票|车票)"
)
_COUNT_TEXT_RE = re.compile(r"([一二两三四五\d])(?:个)?[人位名]")
_CONNECTORS = ("到", "至", "去", "-", "—", "→")


def _uuid_value(raw: object) -> uuid.UUID | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _canvas_passengers(canvas: dict[str, Any]) -> list[dict[str, Any]]:
    raw = canvas.get("passengers")
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        parsed_id = _uuid_value(item.get("id"))
        name = item.get("display_name")
        position = item.get("position")
        if (
            parsed_id is None
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(position, int)
            or isinstance(position, bool)
        ):
            return []
        result.append({"id": parsed_id, "display_name": name.strip(), "position": position})
    result.sort(key=lambda row: row["position"])
    return result


def _canvas_segments(canvas: dict[str, Any]) -> list[dict[str, Any]]:
    raw = canvas.get("segments")
    if not isinstance(raw, list) or not raw:
        return []
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        position = item.get("position")
        origin = item.get("origin")
        destination = item.get("destination")
        if (
            not isinstance(position, int)
            or isinstance(position, bool)
            or not 1 <= position <= 4
            or not isinstance(origin, dict)
            or not isinstance(destination, dict)
        ):
            return []
        origin_city = origin.get("city")
        destination_city = destination.get("city")
        if not isinstance(origin_city, str) or not isinstance(destination_city, str):
            return []
        result.append(
            {
                "position": position,
                "origin_city": origin_city.strip(),
                "destination_city": destination_city.strip(),
                "origin_station": origin.get("station_name"),
                "destination_station": destination.get("station_name"),
            }
        )
    result.sort(key=lambda row: row["position"])
    return result


def _self_passenger_id(passengers: list[dict[str, Any]]) -> uuid.UUID | None:
    for item in passengers:
        if item["position"] == 1:
            return cast(uuid.UUID, item["id"])
    for item in passengers:
        if item["display_name"] == "本人":
            return cast(uuid.UUID, item["id"])
    return None


def _resolve_person_token(
    token: str, passengers: list[dict[str, Any]]
) -> tuple[str, uuid.UUID | None] | None:
    cleaned = token.strip()
    if not cleaned:
        return None
    if _ALL_PASSENGERS_RE.fullmatch(cleaned):
        return ("ALL", None)
    if _SELF_NAME_RE.fullmatch(cleaned) or cleaned == "我":
        self_id = _self_passenger_id(passengers)
        return None if self_id is None else ("ID", self_id)
    matched = [item for item in passengers if item["display_name"] == cleaned]
    if len(matched) == 1:
        return ("ID", matched[0]["id"])
    if len(matched) > 1:
        return None
    return None


def _extract_recipient_tokens(raw_text: str) -> tuple[list[str], bool, bool]:
    """返回（无法解析的指代表达、是否明确指定、是否请求全员）。"""

    tokens: list[str] = []
    matched_phrase = False
    for pattern in (_RECIPIENT_RE, _TICKET_RECIPIENT_RE):
        for match in pattern.finditer(raw_text):
            who = match.group("who").strip()
            if (
                not who
                or _COUNT_PHRASE_RE.fullmatch(who)
                or _SEGMENT_PHRASE_RE.fullmatch(who)
            ):
                continue
            matched_phrase = True
            parts = [part for part in _PERSON_SPLIT_RE.split(who) if part.strip()]
            tokens.extend(parts)
    for match in _HELP_RECIPIENT_RE.finditer(raw_text):
        who = match.group("who").strip()
        if (
            not who
            or who == "我"
            or _COUNT_PHRASE_RE.fullmatch(who)
            or _SEGMENT_PHRASE_RE.fullmatch(who)
        ):
            continue
        matched_phrase = True
        parts = [part for part in _PERSON_SPLIT_RE.split(who) if part.strip()]
        tokens.extend(parts)
    explicit = matched_phrase or bool(_ALL_PASSENGERS_RE.search(raw_text)) or bool(
        _SELF_NAME_RE.search(raw_text)
    )
    all_requested = bool(_ALL_PASSENGERS_RE.search(raw_text))
    return tokens, explicit, all_requested


def _select_passengers(
    raw_text: str, passengers: list[dict[str, Any]], count: object
) -> list[uuid.UUID] | None:
    if not passengers:
        return None
    requested_count = (
        count
        if isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= 5
        else None
    )
    if requested_count is None:
        count_match = _COUNT_TEXT_RE.search(raw_text)
        if count_match is not None:
            parsed_count = _cn_number(count_match.group(1))
            if parsed_count is not None and 1 <= parsed_count <= 5:
                requested_count = parsed_count
    tokens, explicit, all_requested = _extract_recipient_tokens(raw_text)
    selected_ids: set[uuid.UUID] = set()
    for token in tokens:
        resolved = _resolve_person_token(token, passengers)
        if resolved is None:
            # 指代人不在计划内、歧义或无法唯一匹配：不猜测、不扩大为全员。
            return None
        kind, value = resolved
        if kind == "ALL":
            all_requested = True
        elif value is not None:
            selected_ids.add(value)
            explicit = True
    if not explicit and not all_requested:
        # 兼容既有语义：未指定乘车人的“买…票”默认计划内全部乘车人。
        if requested_count is not None and requested_count != len(passengers):
            return None
        return [item["id"] for item in passengers]
    if all_requested:
        if requested_count is not None and requested_count != len(passengers):
            return None
        return [item["id"] for item in passengers]
    if _SELF_NAME_RE.search(raw_text):
        self_id = _self_passenger_id(passengers)
        if self_id is None:
            return None
        selected_ids.add(self_id)
        explicit = True
    for item in passengers:
        if item["display_name"] in raw_text:
            duplicates = [
                row for row in passengers if row["display_name"] == item["display_name"]
            ]
            if len(duplicates) > 1:
                return None
            selected_ids.add(item["id"])
            explicit = True
    if not selected_ids:
        if explicit:
            # 明确指代了人但无法解析到计划内唯一乘车人。
            return None
        if requested_count is not None and requested_count != len(passengers):
            return None
        return [item["id"] for item in passengers]
    if requested_count is not None and requested_count != len(selected_ids):
        return None
    return [item["id"] for item in passengers if item["id"] in selected_ids]


def _cn_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    return None


def _endpoint_names(segment: dict[str, Any]) -> tuple[list[str], list[str]]:
    origins = [segment["origin_city"]]
    destinations = [segment["destination_city"]]
    origin_station = segment.get("origin_station")
    destination_station = segment.get("destination_station")
    if isinstance(origin_station, str) and origin_station.strip():
        origins.append(origin_station.strip())
    if isinstance(destination_station, str) and destination_station.strip():
        destinations.append(destination_station.strip())
    return origins, destinations


def _select_segments(
    raw_text: str, segments: list[dict[str, Any]]
) -> list[int] | None | object:
    """返回所选段位置列表、None（全段）或无效哨兵（无法唯一确定，不派发）。"""

    if not segments:
        return _INVALID_SEGMENTS
    positions = [item["position"] for item in segments]
    position_set = set(positions)
    constraints: list[set[int]] = []
    directions = _DIRECTION_RE.findall(raw_text)
    if directions:
        has_outbound = "去程" in directions
        has_return = "返程" in directions or "回程" in directions
        if has_outbound and has_return:
            constraints.append(set(positions))
        elif has_outbound:
            constraints.append({positions[0]})
        else:
            if len(positions) < 2:
                return _INVALID_SEGMENTS
            constraints.append({positions[-1]})
    if _ONLY_BUY_RE.search(raw_text) and re.search(r"单程", raw_text):
        constraints.append({positions[0]})
    ordinal_matches = list(_ORDINAL_RE.finditer(raw_text))
    if ordinal_matches:
        wanted = set()
        for match in ordinal_matches:
            value = _cn_number(match.group("n"))
            if value is None or value not in position_set:
                return _INVALID_SEGMENTS
            wanted.add(value)
        constraints.append(wanted)
    od_matches: set[int] = set()
    for segment in segments:
        origins, destinations = _endpoint_names(segment)
        for origin in origins:
            for destination in destinations:
                for connector in _CONNECTORS:
                    if f"{origin}{connector}{destination}" in raw_text:
                        od_matches.add(segment["position"])
    if od_matches:
        constraints.append(od_matches)
    elif _OD_BUY_RE.search(raw_text):
        return _INVALID_SEGMENTS
    if not constraints:
        if (
            _ONLY_BUY_RE.search(raw_text)
            and _SEGMENT_WORD_RE.search(raw_text)
        ):
            return _INVALID_SEGMENTS
        return None
    selected = set(constraints[0])
    for item in constraints[1:]:
        selected &= item
    if not selected:
        return _INVALID_SEGMENTS
    return sorted(selected)


def build_booking_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    binding: ConversationBinding,
    registry: Any,
) -> TaskDefinition | None:
    if not registry.is_available("prepare_booking"):
        return None
    ref = _active_plan_ref(binding)
    if ref is None:
        return None
    trip_id, revision = ref
    canvas = binding.focus.get("last_canvas")
    if not isinstance(canvas, dict):
        return None
    if (
        _uuid_value(canvas.get("plan_id")) != trip_id
        or canvas.get("revision") != revision
    ):
        return None
    option_id = _uuid_value(canvas.get("selected_option_id"))
    if option_id is None:
        recommended = canvas.get("recommended_option_ids")
        candidates = (
            [_uuid_value(item) for item in recommended]
            if isinstance(recommended, list)
            else []
        )
        unique = {item for item in candidates if item is not None}
        if len(unique) == 1:
            option_id = next(iter(unique))
    if option_id is None:
        return None
    passengers = _canvas_passengers(canvas)
    if not passengers:
        return None
    segments = _canvas_segments(canvas)
    if not segments:
        return None
    current_fields = (
        {update.field: update.value for update in parse_result.normalized_fields}
        if parse_result.applied
        else {}
    )
    selected = _select_passengers(
        parse_result.raw_text, passengers, current_fields.get("passenger_count")
    )
    if selected is None:
        return None
    selected_segments = _select_segments(parse_result.raw_text, segments)
    if selected_segments is _INVALID_SEGMENTS:
        return None
    params: dict[str, object] = {
        "trip_id": str(trip_id),
        "revision": revision,
        "option_id": str(option_id),
        "passenger_ids": [str(item) for item in selected],
    }
    if selected_segments is not None:
        params["segment_positions"] = selected_segments
    try:
        PrepareBookingInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(
        task_id="prepare_booking", tool="prepare_booking", params=params
    )


__all__ = ["build_booking_task"]
