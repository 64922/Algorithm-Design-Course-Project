"""Dictionary/rule slot extraction for E0 with original half-open character spans."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from typing import Any

from risawoz.labels import BIO_LABELS, ENTITY_TYPES

from .config import LEXICON_VERSION

BASE_CITIES: tuple[str, ...] = (
    "北京",
    "上海",
    "武汉",
    "广州",
    "深圳",
    "南京",
    "杭州",
    "长沙",
    "郑州",
    "西安",
    "成都",
    "重庆",
    "厦门",
    "天津",
    "苏州",
    "青岛",
    "合肥",
    "济南",
    "大连",
    "沈阳",
    "哈尔滨",
    "长春",
    "石家庄",
    "太原",
    "呼和浩特",
    "南昌",
    "福州",
    "南宁",
    "海口",
    "贵阳",
    "昆明",
    "拉萨",
    "兰州",
    "西宁",
    "银川",
    "乌鲁木齐",
    "宁波",
    "无锡",
    "常州",
    "徐州",
    "温州",
    "佛山",
    "东莞",
    "珠海",
    "三亚",
    "桂林",
    "洛阳",
    "唐山",
    "保定",
    "秦皇岛",
    "大同",
    "包头",
    "泉州",
    "烟台",
    "威海",
    "扬州",
    "镇江",
    "芜湖",
    "嘉兴",
    "绍兴",
    "金华",
    "中山",
    "惠州",
    "江门",
    "湛江",
    "汕头",
    "柳州",
    "遵义",
    "宜昌",
    "襄阳",
    "岳阳",
    "株洲",
    "湘潭",
    "衡阳",
    "赣州",
    "九江",
    "景德镇",
    "北京南",
    "北京西",
    "北京北",
    "上海虹桥",
    "上海南",
    "广州南",
    "广州东",
    "深圳北",
    "深圳东",
    "杭州东",
    "南京南",
    "厦门北",
    "成都东",
    "成都南",
    "汉口",
    "武昌",
    "西安北",
    "重庆北",
    "重庆西",
    "天津南",
    "天津西",
    "苏州北",
    "青岛北",
    "济南西",
    "郑州东",
    "长沙南",
    "合肥南",
    "福州南",
    "南昌西",
    "贵阳北",
    "昆明南",
    "南宁东",
    "兰州西",
)

BASE_TRAIN_TYPES: tuple[str, ...] = (
    "高铁",
    "动车",
    "城际",
    "直达",
    "特快",
    "普快",
    "快速",
)

BASE_SEAT_TYPES: tuple[str, ...] = (
    "商务座",
    "特等座",
    "一等座",
    "二等座",
    "一等卧",
    "二等卧",
    "动卧",
    "软卧",
    "硬卧",
    "硬座",
    "无座",
    "高级软卧",
)

DATE_REGEX = (
    r"(?:(?:这|本|下|上)(?:周|星期|礼拜)[一二三四五六日天]"
    r"|(?:周|星期|礼拜)[一二三四五六日天]"
    r"|(?:今天|明天|后天|大后天|昨天|前天)"
    r"|(?:(?:[0-9]{4}|[一二三四五六七八九〇零]{4})年)?"
    r"(?:[0-9]{1,2}|[一二三四五六七八九十]{1,3})月"
    r"(?:[0-9]{1,2}|[一二三四五六七八九十]{1,3})(?:日|号)?)"
    r"(?:\s*(?:上午|下午|早上|晚上|中午|凌晨|傍晚))?"
)

_DATE_PATTERN = re.compile(DATE_REGEX)

_ENTITY_TO_LEXICON_GROUP = {
    "DEPARTURE": "city",
    "DESTINATION": "city",
    "DATE": "date",
    "TRAIN_TYPE": "train_type",
    "SEAT_TYPE": "seat_type",
}

_GROUP_TO_ENTITY = {
    "city": "DEPARTURE",
    "date": "DATE",
    "train_type": "TRAIN_TYPE",
    "seat_type": "SEAT_TYPE",
}

_GROUP_PRIORITY = {"date": 0, "seat_type": 1, "train_type": 2, "city": 3}

_DEPARTURE_SUFFIX_PATTERN = re.compile(
    r"^(?:出发|发车|始发|启程|走|去|到|至|往|开往|飞往|前往)"
)
_DESTINATION_PREFIX_PATTERN = re.compile(
    r"(?:去|到|至|往|抵达|到达|前往|开往|飞往|赴)[^，。；;,.!?！？]{0,2}$"
)
_DEPARTURE_PREFIX_PATTERN = re.compile(r"(?:从|由|自|于)[^，。；;,.!?！？]{0,2}$")


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def build_slot_lexicon(train_records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Build a deterministic slot lexicon from the frozen base vocab plus training entities."""
    observed: dict[str, set[str]] = {
        "city": set(),
        "date": set(),
        "train_type": set(),
        "seat_type": set(),
    }
    for record in train_records:
        for entity in record.get("entities", []):
            group = _ENTITY_TO_LEXICON_GROUP.get(str(entity["type"]))
            text = str(entity.get("text", "")).strip()
            if group is not None and text and not any(char.isspace() for char in text):
                observed[group].add(text)

    base = {
        "city": sorted(set(BASE_CITIES)),
        "train_type": sorted(set(BASE_TRAIN_TYPES)),
        "seat_type": sorted(set(BASE_SEAT_TYPES)),
    }
    train_observed = {group: sorted(values) for group, values in observed.items()}
    compiled = {
        "city": sorted(set(base["city"]) | set(train_observed["city"])),
        "date": list(train_observed["date"]),
        "train_type": sorted(
            set(base["train_type"]) | set(train_observed["train_type"])
        ),
        "seat_type": sorted(
            set(base["seat_type"]) | set(train_observed["seat_type"])
        ),
    }
    payload: dict[str, Any] = {
        "version": LEXICON_VERSION,
        "base": base,
        "train_observed": train_observed,
        "compiled": compiled,
        "date_regex": DATE_REGEX,
    }
    payload["hash"] = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return payload


def _validate_entities_for_bio(
    utterance: str, entities: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for entity in entities:
        entity_type = str(entity.get("type", ""))
        if entity_type not in ENTITY_TYPES:
            raise ValueError(f"unknown entity type: {entity_type!r}")
        start = int(entity["start"])
        end = int(entity["end"])
        if start < 0 or end > len(utterance) or start >= end:
            raise ValueError(f"invalid entity span {start}:{end}")
        readback = utterance[start:end]
        if "text" in entity and str(entity["text"]) != readback:
            raise ValueError(
                f"entity text {entity['text']!r} does not match source span {readback!r}"
            )
        normalized.append(
            {"type": entity_type, "start": start, "end": end, "text": readback}
        )
    normalized.sort(key=lambda item: (item["start"], item["end"]))
    for previous, current in zip(normalized, normalized[1:], strict=False):
        if current["start"] < previous["end"]:
            raise ValueError(f"overlapping entity spans at {current['start']}")
    return normalized


def entities_to_char_labels(
    utterance: str, entities: Sequence[dict[str, Any]]
) -> list[str]:
    """Encode non-overlapping entities as frozen 11-class char BIO labels."""
    normalized = _validate_entities_for_bio(utterance, entities)
    labels = ["O"] * len(utterance)
    for entity in normalized:
        entity_type = entity["type"]
        labels[entity["start"]] = f"B-{entity_type}"
        for position in range(entity["start"] + 1, entity["end"]):
            labels[position] = f"I-{entity_type}"
    if any(label not in BIO_LABELS for label in labels):
        raise ValueError("encoded BIO label outside frozen schema")
    return labels


def char_labels_to_entities(utterance: str, char_labels: Sequence[str]) -> list[dict[str, Any]]:
    """Decode frozen char BIO labels back to original half-open entity spans."""
    labels = list(char_labels)
    if len(labels) != len(utterance):
        raise ValueError("char_labels length does not match utterance length")
    entities: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            current["text"] = utterance[current["start"] : current["end"]]
            entities.append(current)
            current = None

    for position, label in enumerate(labels):
        if label not in BIO_LABELS:
            raise ValueError(f"label outside frozen BIO schema: {label!r}")
        if label == "O":
            flush()
            continue
        prefix, entity_type = label.split("-", 1)
        if entity_type not in ENTITY_TYPES:
            raise ValueError(f"unknown BIO entity type: {entity_type!r}")
        if prefix == "B":
            flush()
            current = {
                "type": entity_type,
                "start": position,
                "end": position + 1,
                "text": "",
            }
        else:
            if current is None or current["type"] != entity_type:
                raise ValueError(f"I label without matching B at position {position}")
            current["end"] = position + 1
    flush()
    return entities


class SlotExtractor:
    """Longest-match, non-overlapping dictionary and rule slot extractor."""

    def __init__(self, lexicon: dict[str, Any]):
        if lexicon.get("version") != LEXICON_VERSION:
            raise ValueError(f"unsupported lexicon version: {lexicon.get('version')!r}")
        self.lexicon = lexicon
        self.date_pattern = re.compile(str(lexicon["date_regex"]))
        term_groups: dict[str, str] = {}
        compiled = lexicon["compiled"]
        for group in ("date", "seat_type", "train_type", "city"):
            for term in compiled.get(group, []):
                if not term:
                    continue
                if term not in term_groups:
                    term_groups[term] = group
        # When a term appears in multiple groups, keep the higher-priority group.
        for group in sorted(compiled, key=lambda name: _GROUP_PRIORITY[name]):
            for term in compiled.get(group, []):
                if term in term_groups and _GROUP_PRIORITY[group] < _GROUP_PRIORITY[
                    term_groups[term]
                ]:
                    term_groups[term] = group
        self._term_groups = term_groups
        self._max_term_length = max((len(term) for term in term_groups), default=0)

    def _dictionary_candidates(self, utterance: str) -> list[tuple[int, int, str]]:
        candidates: list[tuple[int, int, str]] = []
        length = len(utterance)
        for start in range(length):
            max_size = min(self._max_term_length, length - start)
            for size in range(max_size, 0, -1):
                term = utterance[start : start + size]
                group = self._term_groups.get(term)
                if group is not None:
                    candidates.append((start, start + size, group))
                    # Longest term at this start for this group is enough; shorter
                    # terms at the same start may still belong to another group.
        return candidates

    def _select_non_overlapping(
        self, candidates: Iterable[tuple[int, int, str]]
    ) -> list[tuple[int, int, str]]:
        unique = set(candidates)
        ordered = sorted(
            unique,
            key=lambda item: (
                -(item[1] - item[0]),
                item[0],
                _GROUP_PRIORITY[item[2]],
                item[2],
            ),
        )
        selected: list[tuple[int, int, str]] = []
        for start, end, group in ordered:
            if any(
                max(start, other_start) < min(end, other_end)
                for other_start, other_end, _other_group in selected
            ):
                continue
            selected.append((start, end, group))
        return sorted(selected, key=lambda item: (item[0], item[1], item[2]))

    def _city_role(
        self, utterance: str, start: int, end: int, city_order_index: int
    ) -> str:
        prefix = re.sub(r"\s+", "", utterance[max(0, start - 6) : start])
        suffix = re.sub(r"\s+", "", utterance[end : min(len(utterance), end + 6)])
        if _DEPARTURE_SUFFIX_PATTERN.match(suffix):
            return "DEPARTURE"
        if _DESTINATION_PREFIX_PATTERN.search(prefix):
            return "DESTINATION"
        if _DEPARTURE_PREFIX_PATTERN.search(prefix):
            return "DEPARTURE"
        return "DEPARTURE" if city_order_index == 0 else "DESTINATION"

    def extract(self, utterance: str) -> list[dict[str, Any]]:
        """Extract entities with exact original half-open spans; never fabricate."""
        candidates = self._dictionary_candidates(utterance)
        for match in self.date_pattern.finditer(utterance):
            if match.end() > match.start():
                candidates.append((match.start(), match.end(), "date"))
        selected = self._select_non_overlapping(candidates)
        city_spans = [(start, end) for start, end, group in selected if group == "city"]
        entities: list[dict[str, Any]] = []
        for start, end, group in selected:
            if group == "city":
                role = self._city_role(
                    utterance, start, end, city_spans.index((start, end))
                )
                entity_type = role
            else:
                entity_type = _GROUP_TO_ENTITY[group]
            entities.append(
                {
                    "type": entity_type,
                    "start": start,
                    "end": end,
                    "text": utterance[start:end],
                }
            )
        entities.sort(key=lambda item: (item["start"], item["end"]))
        for entity in entities:
            if utterance[entity["start"] : entity["end"]] != entity["text"]:
                raise AssertionError("slot span does not read back to original text")
        return entities
