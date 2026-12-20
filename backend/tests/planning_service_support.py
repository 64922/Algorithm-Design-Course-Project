from __future__ import annotations

from datetime import UTC, date, datetime

from planning_support import (
    city_location,
    make_passengers,
    make_plan,
    make_segment,
    make_train,
    offer,
    sh_dt,
)

from app.core.time import to_utc
from app.railway.enums import SeatType, TrainType
from app.railway.schemas import Train

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


class FakeLookup:
    def __init__(
        self,
        routes: dict[tuple[str, str], list[Train]],
        failures: set[tuple[str, str]] | None = None,
    ) -> None:
        self.routes = routes
        self.failures = failures or set()
        self.calls: list[tuple[str, str, datetime, datetime]] = []

    def find_trains_between(
        self,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        train_types: list[TrainType] | None = None,
        seat_types: list[SeatType] | None = None,
    ) -> list[Train]:
        self.calls.append((origin, destination, departure_from, departure_to))
        if (origin, destination) in self.failures:
            raise RuntimeError("secret failure C:\\Users\\private\\railmind.db API_KEY=sk-secret")
        trains = self.routes.get((origin, destination), [])
        filtered = [
            train
            for train in trains
            if to_utc(departure_from)
            <= to_utc(train.departure_at)
            < to_utc(departure_to)
        ]
        if train_types:
            filtered = [train for train in filtered if train.train_type in set(train_types)]
        if seat_types:
            filtered = [
                train
                for train in filtered
                if any(seat.seat_type in set(seat_types) for seat in train.seats)
            ]
        return sorted(
            filtered,
            key=lambda train: (train.departure_at, train.train_number, str(train.candidate_id)),
        )


def _second_class_train(
    train_number: str,
    origin: str,
    destination: str,
    departure: datetime,
    arrival: datetime,
    *,
    price_fen: int | None = 30000,
    remaining: int | None = 10,
    extra_seats: list[object] | None = None,
) -> Train:
    seats = [offer(SeatType.SECOND_CLASS, price_fen, remaining)]
    if extra_seats:
        seats.extend(extra_seats)  # type: ignore[arg-type]
    return make_train(train_number, origin, destination, departure, arrival, seats=seats)


def _beijing_shanghai_routes() -> dict[tuple[str, str], list[Train]]:
    return {
        ("北京", "上海"): [
            _second_class_train(
                "G531",
                "VNP",
                "AOH",
                sh_dt(25, 6, 8),
                sh_dt(25, 12, 4),
                price_fen=39000,
                remaining=2,
            )
        ],
        ("北京", "HKN"): [
            _second_class_train(
                "D901",
                "BXP",
                "HKN",
                sh_dt(25, 21, 0),
                sh_dt(26, 6, 0),
                price_fen=26000,
                remaining=5,
            )
        ],
        ("HKN", "上海"): [
            _second_class_train(
                "G2368",
                "HKN",
                "AOH",
                sh_dt(26, 7, 38),
                sh_dt(26, 13, 2),
                price_fen=37100,
                remaining=5,
            )
        ],
        ("北京", "WHN"): [
            _second_class_train(
                "G501",
                "BXP",
                "WHN",
                sh_dt(25, 8, 0),
                sh_dt(25, 12, 0),
                price_fen=33000,
                remaining=10,
            )
        ],
        ("WHN", "上海"): [
            _second_class_train(
                "G1022",
                "WHN",
                "AOH",
                sh_dt(26, 9, 0),
                sh_dt(26, 13, 45),
                price_fen=37100,
                remaining=10,
            )
        ],
    }


def _segment_plan(
    *,
    passengers: int = 1,
    origin: str = "北京",
    destination: str = "上海",
    seat_types: list[SeatType] | None = None,
    direct_only: bool = False,
    hard_budget: object | None = None,
    preferred_budget: object | None = None,
    plan_direct_only: bool = False,
    departure_after: datetime | None = None,
    arrival_before: datetime | None = None,
):
    segment = make_segment(
        1,
        city_location(origin),
        city_location(destination),
        date(2026, 12, 25),
        seat_types=seat_types,
        direct_only=direct_only,
        departure_after=departure_after,
        arrival_before=arrival_before,
    )
    return make_plan(
        [segment],
        passengers=make_passengers(passengers),
        hard_budget=hard_budget,  # type: ignore[arg-type]
        preferred_budget=preferred_budget,  # type: ignore[arg-type]
        direct_only=plan_direct_only,
    )
