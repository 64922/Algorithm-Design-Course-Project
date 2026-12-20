from __future__ import annotations

from enum import StrEnum


class TripType(StrEnum):
    ONE_WAY = "ONE_WAY"
    ROUND_TRIP = "ROUND_TRIP"
    MULTI_CITY = "MULTI_CITY"


class TripStatus(StrEnum):
    DRAFT = "DRAFT"
    SAVED = "SAVED"


class BudgetScope(StrEnum):
    TRIP_TOTAL = "TRIP_TOTAL"
    TRIP_PER_PERSON = "TRIP_PER_PERSON"
    SEGMENT_TOTAL = "SEGMENT_TOTAL"
    SEGMENT_PER_PERSON = "SEGMENT_PER_PERSON"


class BudgetMode(StrEnum):
    HARD = "HARD"
    PREFERRED = "PREFERRED"
