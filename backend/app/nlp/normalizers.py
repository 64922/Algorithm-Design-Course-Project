"""字段归一化入口：按领域拆分后在此统一导出。"""

from __future__ import annotations

from app.nlp.amounts import (
    BudgetMatch,  # noqa: F401
    CountMatch,  # noqa: F401
    extract_budget,  # noqa: F401
    extract_passenger_counts,  # noqa: F401
)
from app.nlp.chinese_numbers import chinese_to_number  # noqa: F401
from app.nlp.geo import (
    CITY_SET,  # noqa: F401
    CITY_STATIONS,  # noqa: F401
    SEAT_ALIASES,  # noqa: F401
    STATION_MAP,  # noqa: F401
    TRAIN_TYPE_ALIASES,  # noqa: F401
    AliasMatch,  # noqa: F401
    LocationSpan,  # noqa: F401
    find_location_spans,  # noqa: F401
    find_seat_types,  # noqa: F401
    find_train_number,  # noqa: F401
    find_train_types,  # noqa: F401
    resolve_location_name,  # noqa: F401
)
from app.nlp.temporal import (
    SHANGHAI_TZ_NAME,  # noqa: F401
    DateIssue,  # noqa: F401
    DateMatch,  # noqa: F401
    TimeMatch,  # noqa: F401
    extract_dates,  # noqa: F401
    extract_times,  # noqa: F401
)

__all__ = [
    "AliasMatch",
    "BudgetMatch",
    "CITY_SET",
    "CITY_STATIONS",
    "CountMatch",
    "DateIssue",
    "DateMatch",
    "LocationSpan",
    "SEAT_ALIASES",
    "SHANGHAI_TZ_NAME",
    "STATION_MAP",
    "TRAIN_TYPE_ALIASES",
    "TimeMatch",
    "chinese_to_number",
    "extract_budget",
    "extract_dates",
    "extract_passenger_counts",
    "extract_times",
    "find_location_spans",
    "find_seat_types",
    "find_train_number",
    "find_train_types",
    "resolve_location_name",
]
