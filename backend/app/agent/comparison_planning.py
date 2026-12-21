"""确定性文字比较/推荐/采用/组合规划：仅基于当前会话 last_canvas 与结果集。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from pydantic import ValidationError

from app.agent.comparison_tool_schemas import CompareTripsInput
from app.agent.recommend_tool_schemas import RecommendTripsInput
from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_schemas import ModifyTripInput
from app.agent.trip_plan_fields import _active_plan_ref
from app.nlp.schemas import ParseResult
from app.planning.modification_schemas import PlanChanges

_FUZZY_RE = re.compile(r"不要太晚|别太晚|晚一点|早一点|稍晚|稍早|太晚")
_CONCRETE_TIME_RE = re.compile(r"\d{1,2}\s*[:：]\s*\d{2}|\d{1,2}\s*点")
_OUTBOUND_RE = re.compile(r"去程")
_RETURN_RE = re.compile(r"返程|回程|回来")
_COMBO_CUE_RE = re.compile(r"组合|搭配|配上|配")
_CUE_RE = re.compile(
    r"(?:采用|选择|选|就要|就用|就第|用第|我要|用|就)\s*"
    r"(?:第|最便宜|便宜|最快|经济|时间|舒适|综合|备选)"
)
_TOKEN_RE = re.compile(
    r"第\s*([一二三四1234])\s*(?:套|个|项|种|方案)?|"
    r"最便宜|便宜|经济优先|经济|最快|时间优先|时间|舒适优先|舒适|"
    r"综合推荐|综合|备选方案|备选"
)
_ORDINAL = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}


def _last_canvas(binding: ConversationBinding) -> dict[str, Any] | None:
    raw = binding.focus.get("last_canvas")
    return dict(raw) if isinstance(raw, dict) else None


def _comparison_block(canvas: dict[str, Any]) -> dict[str, Any] | None:
    raw = canvas.get("comparison")
    return dict(raw) if isinstance(raw, dict) else None


def _result_set_id(canvas: dict[str, Any]) -> str | None:
    comparison = _comparison_block(canvas)
    raw = None
    if comparison is not None:
        raw = comparison.get("result_set_id")
    if not isinstance(raw, str) or not raw:
        raw = canvas.get("result_set_id")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return None


def _candidate_options(canvas: dict[str, Any]) -> list[dict[str, Any]]:
    comparison = _comparison_block(canvas)
    options: list[dict[str, Any]] = []
    if comparison is not None:
        for item in comparison.get("options") or []:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("option_id")
            if not isinstance(raw_id, str):
                continue
            try:
                option_id = str(uuid.UUID(raw_id))
            except ValueError:
                continue
            raw_tags = item.get("tags")
            tags: list[Any] = raw_tags if isinstance(raw_tags, list) else []
            options.append(
                {
                    "option_id": option_id,
                    "tags": [str(tag) for tag in tags],
                    "total_price_fen": item.get("total_price_fen"),
                    "total_travel_minutes": item.get("total_travel_minutes"),
                    "score_breakdowns": item.get("score_breakdowns") or [],
                }
            )
        if options:
            return options
    for raw_id in canvas.get("recommended_option_ids") or []:
        if not isinstance(raw_id, str):
            continue
        try:
            option_id = str(uuid.UUID(raw_id))
        except ValueError:
            continue
        if all(item["option_id"] != option_id for item in options):
            options.append(
                {
                    "option_id": option_id,
                    "tags": [],
                    "total_price_fen": None,
                    "total_travel_minutes": None,
                    "score_breakdowns": [],
                }
            )
    return options


def _tag_index(options: list[dict[str, Any]], tags: tuple[str, ...]) -> int | None:
    for tag in tags:
        for index, option in enumerate(options):
            if tag in option["tags"]:
                return index
    return None


def _profile_score(option: dict[str, Any], profile: str) -> float | None:
    for breakdown in option["score_breakdowns"]:
        if isinstance(breakdown, dict) and breakdown.get("profile") == profile:
            value = breakdown.get("total_score")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
    return None


def _numeric_min_index(
    options: list[dict[str, Any]], key: str
) -> int | None:
    values: list[tuple[int, float]] = []
    for index, option in enumerate(options):
        value = option.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            values.append((index, float(value)))
    if not values:
        return None
    best = min(value for _, value in values)
    winners = [index for index, value in values if value == best]
    return winners[0] if len(winners) == 1 else None


def _score_max_index(
    options: list[dict[str, Any]], profile: str
) -> int | None:
    scored = [
        (index, score)
        for index in range(len(options))
        if (score := _profile_score(options[index], profile)) is not None
    ]
    if not scored:
        return None
    best = max(score for _, score in scored)
    winners = [index for index, score in scored if score == best]
    return winners[0] if len(winners) == 1 else None


def _resolve_token(token: str, options: list[dict[str, Any]]) -> int | None:
    ordinal_match = re.match(r"第\s*([一二三四1234])", token)
    if ordinal_match is not None:
        ordinal_index = _ORDINAL[ordinal_match.group(1)] - 1
        return ordinal_index if 0 <= ordinal_index < len(options) else None
    if token in {"最便宜", "便宜"}:
        index = _tag_index(options, ("CHEAPEST",))
        if index is not None:
            return index
        return _numeric_min_index(options, "total_price_fen")
    if token == "最快":
        index = _tag_index(options, ("FASTEST",))
        if index is not None:
            return index
        return _numeric_min_index(options, "total_travel_minutes")
    if token in {"综合推荐", "综合"}:
        index = _tag_index(options, ("COMPREHENSIVE",))
        return index if index is not None else (0 if options else None)
    if token in {"经济优先", "经济"}:
        index = _tag_index(options, ("ECONOMY", "CHEAPEST"))
        return index if index is not None else _score_max_index(options, "ECONOMY")
    if token in {"时间优先", "时间"}:
        index = _tag_index(options, ("TIME", "FASTEST"))
        return index if index is not None else _score_max_index(options, "TIME")
    if token in {"舒适优先", "舒适"}:
        index = _tag_index(options, ("COMFORT",))
        return index if index is not None else _score_max_index(options, "COMFORT")
    if token in {"备选方案", "备选"}:
        return _tag_index(options, ("ALTERNATIVE",))
    return None


def _fuzzy_without_time(text: str) -> bool:
    return bool(_FUZZY_RE.search(text)) and not bool(_CONCRETE_TIME_RE.search(text))


def _modify_task(
    binding: ConversationBinding,
    selection: dict[str, Any],
) -> TaskDefinition | None:
    ref = _active_plan_ref(binding)
    if ref is None:
        return None
    trip_id, revision = ref
    try:
        parsed = PlanChanges.model_validate({"selection": selection})
        params = {
            "trip_id": str(trip_id),
            "revision": revision,
            "changes": parsed.model_dump(mode="json", exclude_unset=True, exclude_none=True),
        }
        ModifyTripInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id="modify_trip", tool="modify_trip", params=params)


def build_adoption_task(
    parse_result: ParseResult, binding: ConversationBinding
) -> TaskDefinition | None:
    text = parse_result.raw_text.strip()
    if not text or _fuzzy_without_time(text):
        return None
    canvas = _last_canvas(binding)
    if canvas is None:
        return None
    result_set_id = _result_set_id(canvas)
    options = _candidate_options(canvas)
    if result_set_id is None or not options:
        return None
    outbound_match = _OUTBOUND_RE.search(text)
    return_match = _RETURN_RE.search(text)
    tokens = [
        (match.start(), match.group(0).strip())
        for match in _TOKEN_RE.finditer(text)
    ]
    intents = {intent.value for intent in parse_result.business_intents}
    if outbound_match is not None or return_match is not None:
        if outbound_match is None or return_match is None:
            return None
        if (
            "COMPARE_OPTIONS" in intents
            and not _COMBO_CUE_RE.search(text)
            and not _CUE_RE.search(text)
        ):
            return None
        segments = canvas.get("segments")
        if not isinstance(segments, list) or len(segments) != 2:
            return None
        keywords = sorted(
            [
                (outbound_match.start(), len(outbound_match.group(0)), "OUT"),
                (return_match.start(), len(return_match.group(0)), "RET"),
            ],
            key=lambda item: item[0],
        )
        filler = re.compile(
            r"^[\s，,。；;、:：的这那方案个项种套采用选择选用就要就用就第用选]*$"
        )
        assigned_tokens: dict[str, str] = {}
        for token_start, token in tokens:
            token_end = token_start + len(token)
            preceding = sorted(
                [
                    item
                    for item in keywords
                    if item[0] + item[1] <= token_start
                ],
                key=lambda item: item[0],
                reverse=True,
            )
            following = sorted(
                [item for item in keywords if item[0] >= token_end],
                key=lambda item: item[0],
            )
            kind: str | None = None
            if preceding and filler.match(text[preceding[0][0] + preceding[0][1] : token_start]):
                kind = preceding[0][2]
            elif following and filler.match(text[token_end : following[0][0]]):
                kind = following[0][2]
            else:
                distances = [
                    (abs(token_start - start), 0 if start > token_start else 1, kind_name)
                    for start, _, kind_name in keywords
                ]
                distances.sort(key=lambda item: (item[0], item[1]))
                if (
                    len(distances) == 2
                    and distances[0][0] == distances[1][0]
                    and distances[0][1] == distances[1][1]
                ):
                    return None
                kind = distances[0][2]
            if kind in assigned_tokens and assigned_tokens[kind] != token:
                return None
            assigned_tokens[kind] = token
        if set(assigned_tokens) != {"OUT", "RET"}:
            return None
        out_index = _resolve_token(assigned_tokens["OUT"], options)
        ret_index = _resolve_token(assigned_tokens["RET"], options)
        if out_index is None or ret_index is None:
            return None
        segment_ids = [
            options[out_index]["option_id"],
            options[ret_index]["option_id"],
        ]
        return _modify_task(
            binding,
            {"result_set_id": result_set_id, "segment_option_ids": segment_ids},
        )
    if _COMBO_CUE_RE.search(text) and "组合" in text:
        return None
    if not _CUE_RE.search(text):
        return None
    resolved_indices: set[int] = set()
    for _, token in tokens:
        index = _resolve_token(token, options)
        if index is None:
            return None
        resolved_indices.add(index)
    if len(resolved_indices) != 1:
        return None
    chosen = next(iter(resolved_indices))
    return _modify_task(
        binding,
        {"result_set_id": result_set_id, "option_id": options[chosen]["option_id"]},
    )


def build_compare_trips_task(binding: ConversationBinding) -> TaskDefinition | None:
    canvas = _last_canvas(binding)
    if canvas is None:
        return None
    result_set_id = _result_set_id(canvas)
    options = _candidate_options(canvas)
    option_ids: list[str] = []
    for option in options:
        if option["option_id"] not in option_ids:
            option_ids.append(option["option_id"])
    option_ids = option_ids[:3]
    if result_set_id is None or len(option_ids) < 2:
        return None
    params = {"result_set_id": result_set_id, "option_ids": option_ids}
    try:
        CompareTripsInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id="compare_trips", tool="compare_trips", params=params)


def _recommend_preferences(raw_text: str) -> dict[str, str] | None:
    if re.search(r"经济|便宜|省钱|划算", raw_text):
        return {"profile": "ECONOMY"}
    if re.search(r"舒适", raw_text):
        return {"profile": "COMFORT"}
    if re.search(r"时间优先|最快|赶时间|时间", raw_text):
        return {"profile": "TIME"}
    return None


def build_recommend_trips_task(
    parse_result: ParseResult, binding: ConversationBinding
) -> TaskDefinition | None:
    canvas = _last_canvas(binding)
    if canvas is None:
        return None
    result_set_id = _result_set_id(canvas)
    if result_set_id is None:
        return None
    params: dict[str, Any] = {"result_set_id": result_set_id}
    preferences = _recommend_preferences(parse_result.raw_text)
    if preferences is not None:
        params["preferences"] = preferences
    try:
        RecommendTripsInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(
        task_id="recommend_trips", tool="recommend_trips", params=params
    )


__all__ = [
    "build_adoption_task",
    "build_compare_trips_task",
    "build_recommend_trips_task",
]
