from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.time import to_utc, utc_now
from app.planning.collection import (
    CandidateCollector,
    DirectCollection,
    LookupCache,
    TrainLookup,
)
from app.planning.composition import compose_option_evaluations
from app.planning.enums import (
    CoverageMode,
    ExpansionReason,
    GapSeverity,
    IssueCode,
    OptionVerdict,
)
from app.planning.recommendation import recommend_trip_plan
from app.planning.schemas import (
    PlanningRequest,
    PlanningResult,
    RecommendationPreferences,
    SearchGap,
    SearchScope,
    SegmentSearchScope,
    TransferHubScope,
)
from app.planning.source_support import (
    ScopedTrainLookup,
    coverage_note,
    planning_disclaimer,
)
from app.planning.transfer import (
    LocalTransferRelation,
    StationTransferPolicy,
)
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
from app.railway.online_client import JisuOnlineClient
from app.railway.online_errors import OnlineFailureCallback
from app.railway.service import RailwayQueryService
from app.trips.schemas import PlanLeg, PlanSegment, TripPlan

Clock = Callable[[], datetime]


class SessionProvider(Protocol):
    def session(self) -> AbstractContextManager[Session]: ...


@dataclass(frozen=True)
class _ExpansionDecision:
    expanded: bool
    reason: ExpansionReason


class PlanningService:
    """基于标准化车次执行直达优先、有限中转扩展、约束校验与解释输出。"""

    def __init__(
        self,
        database: SessionProvider | None = None,
        *,
        railway: TrainLookup | None = None,
        clock: Clock = utc_now,
        transfer_policy: StationTransferPolicy | None = None,
        transfer_relation: LocalTransferRelation | None = None,
        online_client: JisuOnlineClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        if railway is None:
            if database is None:
                raise ValueError("PlanningService 需要 database 或 railway")
            railway = RailwayQueryService(
                database,
                clock=clock,
                online_client=online_client,
                settings=settings,
            )
        self._railway = railway
        self._policy = transfer_policy or StationTransferPolicy()
        self._relation = transfer_relation or LocalTransferRelation()
        self._collector = CandidateCollector(railway, self._policy, self._relation)
        self._clock = clock

    def plan_request(
        self,
        request: PlanningRequest,
        *,
        source: DataSource = SOURCE_LOCAL_SIMULATED,
    ) -> PlanningResult:
        return self.plan_trip(
            request.plan,
            direct_only=request.direct_only,
            compare_transfers=request.compare_transfers,
            preferences=request.preferences,
            source=source,
        )

    @staticmethod
    def _decide_expansion(
        segment: PlanSegment,
        *,
        plan_direct_only: bool,
        compare_transfers: bool,
        direct_feasible: bool,
    ) -> _ExpansionDecision:
        if plan_direct_only:
            return _ExpansionDecision(False, ExpansionReason.DIRECT_ONLY_REQUESTED)
        if segment.constraints.direct_only:
            return _ExpansionDecision(False, ExpansionReason.SEGMENT_DIRECT_ONLY)
        if compare_transfers:
            return _ExpansionDecision(True, ExpansionReason.COMPARE_TRANSFERS_REQUESTED)
        if not direct_feasible:
            return _ExpansionDecision(
                True, ExpansionReason.DIRECT_CANNOT_SATISFY_HARD_CONSTRAINTS
            )
        return _ExpansionDecision(False, ExpansionReason.DIRECT_SATISFIES_HARD_CONSTRAINTS)

    def _collect_direct_stage(
        self,
        ordered_segments: list[PlanSegment],
        passenger_count: int,
        gaps: list[SearchGap],
        cache: LookupCache,
        *,
        reuse_locked_legs: bool = False,
        collector: CandidateCollector,
    ) -> tuple[dict[int, DirectCollection], dict[int, list[list[PlanLeg]]]]:
        direct_results: dict[int, DirectCollection] = {}
        direct_options_by_position: dict[int, list[list[PlanLeg]]] = {}
        for segment in ordered_segments:
            if reuse_locked_legs and segment.legs:
                collection = DirectCollection(
                    options=[segment.legs], train_count=1, lookup_failed=False
                )
            else:
                collection = collector.collect_direct(
                    segment, passenger_count, gaps, cache=cache
                )
            direct_results[segment.position] = collection
            direct_options_by_position[segment.position] = collection.options
        return direct_results, direct_options_by_position

    def _expand_segment_options(
        self,
        segment: PlanSegment,
        decision: _ExpansionDecision,
        collection: DirectCollection,
        *,
        plan_direct_only: bool,
        passenger_count: int,
        gaps: list[SearchGap],
        cache: LookupCache,
        collector: CandidateCollector,
    ) -> tuple[list[list[PlanLeg]], list[TransferHubScope], list[str], bool]:
        position = segment.position
        final_options = list(collection.options)
        hub_scopes: list[TransferHubScope] = []
        missing_coverage: list[str] = []
        hubs_checked = False
        if decision.expanded:
            hubs = collector.hubs_for(segment)
            if not hubs:
                missing_coverage.append("本地关系无可用中转站，未检查中转站")
                if not collection.options:
                    gaps.append(
                        SearchGap(
                            code=IssueCode.NO_TRANSFER_RELATION,
                            severity=GapSeverity.CONFLICT,
                            message=(
                                f"行程段 {position} 本地中转关系无可用中转站，"
                                "直达也未找到可用车次"
                            ),
                            segment_position=position,
                        )
                    )
            else:
                transfer_options, hub_scopes = collector.collect_transfer(
                    segment, hubs, passenger_count, gaps, cache=cache
                )
                hubs_checked = bool(hub_scopes)
                final_options = collection.options + transfer_options
        else:
            if plan_direct_only:
                missing_coverage.append("用户要求仅直达，未扩展中转站")
            elif segment.constraints.direct_only:
                missing_coverage.append("该行程段要求仅直达，未扩展中转站")
            elif decision.reason is ExpansionReason.DIRECT_SATISFIES_HARD_CONSTRAINTS:
                missing_coverage.append("直达组合已满足硬性条件，未扩展中转站")
        if collection.lookup_failed:
            missing_coverage.append("直达查询失败，结果待核实")
        return final_options, hub_scopes, missing_coverage, hubs_checked

    @staticmethod
    def _append_no_match_gap(
        gaps: list[SearchGap],
        *,
        position: int,
        decision: _ExpansionDecision,
        direct_only: bool,
        hub_scopes: list[TransferHubScope],
    ) -> None:
        if direct_only:
            gaps.append(
                SearchGap(
                    code=IssueCode.DIRECT_ONLY_UNAVAILABLE,
                    severity=GapSeverity.CONFLICT,
                    message=(
                        f"行程段 {position} 仅查直达：未找到满足车型或席别限制的"
                        "直达车次（未扩展中转站）"
                    ),
                    segment_position=position,
                )
            )
        elif not decision.expanded:
            gaps.append(
                SearchGap(
                    code=IssueCode.NO_MATCHING_SERVICE,
                    severity=GapSeverity.CONFLICT,
                    message=f"行程段 {position} 已查直达范围未找到可用车次或席别",
                    segment_position=position,
                )
            )
        elif not any(hub.lookup_failed for hub in hub_scopes):
            gaps.append(
                SearchGap(
                    code=IssueCode.NO_MATCHING_SERVICE,
                    severity=GapSeverity.CONFLICT,
                    message=(
                        f"行程段 {position} 已查直达与本地中转站（最多 3 个）"
                        "未找到可用车次组合"
                    ),
                    segment_position=position,
                )
            )

    def plan_trip(
        self,
        plan: TripPlan,
        *,
        direct_only: bool = False,
        compare_transfers: bool = False,
        preferences: RecommendationPreferences | None = None,
        reuse_locked_legs: bool = False,
        source: DataSource = SOURCE_LOCAL_SIMULATED,
        cancel_check: Callable[[], bool] | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> PlanningResult:
        queried_at = to_utc(self._clock())
        passenger_count = len(plan.passengers)
        ordered_segments = sorted(plan.segments, key=lambda item: item.position)
        plan_direct_only = plan.constraints.direct_only or direct_only
        gaps: list[SearchGap] = []
        cache = LookupCache()
        if (
            source is not SOURCE_LOCAL_SIMULATED
            or cancel_check is not None
            or on_online_error is not None
        ):
            lookup = ScopedTrainLookup(
                self._railway,
                source=source,
                cancel_check=cancel_check,
                on_online_error=on_online_error,
            )
            collector = CandidateCollector(lookup, self._policy, self._relation)
        else:
            collector = self._collector
        direct_results, direct_options_by_position = self._collect_direct_stage(
            ordered_segments,
            passenger_count,
            gaps,
            cache,
            reuse_locked_legs=reuse_locked_legs,
            collector=collector,
        )

        direct_evaluations = compose_option_evaluations(
            plan, direct_options_by_position, policy=self._policy
        )
        direct_feasible = any(
            evaluation.verdict is OptionVerdict.FEASIBLE for evaluation in direct_evaluations
        )
        decisions = {
            segment.position: self._decide_expansion(
                segment,
                plan_direct_only=plan_direct_only,
                compare_transfers=compare_transfers,
                direct_feasible=direct_feasible,
            )
            for segment in ordered_segments
        }
        locked_positions = {
            segment.position
            for segment in ordered_segments
            if reuse_locked_legs and segment.legs
        }

        final_options_by_position = {
            position: list(options)
            for position, options in direct_options_by_position.items()
        }
        expanded_positions: list[int] = []
        any_hubs_checked = False
        segment_scopes: list[SegmentSearchScope] = []
        for segment in ordered_segments:
            position = segment.position
            decision = decisions[position]
            collection = direct_results[position]
            effective_segment_direct_only = (
                plan_direct_only or segment.constraints.direct_only
            )
            if position in locked_positions:
                final_options = [segment.legs]
                hub_scopes: list[TransferHubScope] = []
                missing_coverage = ["已保留原选择，未重新查询该行程段"]
                hubs_checked = False
            else:
                (
                    final_options,
                    hub_scopes,
                    missing_coverage,
                    hubs_checked,
                ) = self._expand_segment_options(
                    segment,
                    decision,
                    collection,
                    plan_direct_only=plan_direct_only,
                    passenger_count=passenger_count,
                    gaps=gaps,
                    cache=cache,
                    collector=collector,
                )
            any_hubs_checked = any_hubs_checked or hubs_checked
            final_options_by_position[position] = final_options
            if decision.expanded:
                expanded_positions.append(position)
            if not collection.lookup_failed and not final_options:
                self._append_no_match_gap(
                    gaps,
                    position=position,
                    decision=decision,
                    direct_only=effective_segment_direct_only,
                    hub_scopes=hub_scopes,
                )
            segment_scopes.append(
                SegmentSearchScope(
                    segment_position=position,
                    origin=segment.origin,
                    destination=segment.destination,
                    departure_date=segment.constraints.departure_date,
                    direct_only=effective_segment_direct_only,
                    direct_train_count=collection.train_count,
                    direct_option_count=len(collection.options),
                    transfer_expanded=decision.expanded,
                    expansion_reason=decision.reason,
                    transfer_hubs_checked=hub_scopes,
                    missing_coverage=missing_coverage,
                )
            )

        if expanded_positions:
            final_evaluations = compose_option_evaluations(
                plan, final_options_by_position, policy=self._policy
            )
        else:
            final_evaluations = direct_evaluations
        feasible = [
            evaluation
            for evaluation in final_evaluations
            if evaluation.verdict is OptionVerdict.FEASIBLE
        ]
        conflicts = [
            evaluation
            for evaluation in final_evaluations
            if evaluation.verdict is OptionVerdict.CONFLICT
        ]
        unverified = [
            evaluation
            for evaluation in final_evaluations
            if evaluation.verdict is OptionVerdict.UNVERIFIED
        ]
        any_lookup_failed = any(
            item.lookup_failed for item in direct_results.values()
        ) or any(
            hub.lookup_failed
            for scope in segment_scopes
            for hub in scope.transfer_hubs_checked
        )
        if (
            not feasible
            and not any_lookup_failed
            and not any(
                gap.code is IssueCode.DIRECT_ONLY_UNAVAILABLE for gap in gaps
            )
        ):
            direct_only_positions = [
                segment.position
                for segment in ordered_segments
                if plan_direct_only or segment.constraints.direct_only
            ]
            if direct_only_positions:
                gaps.append(
                    SearchGap(
                        code=IssueCode.DIRECT_ONLY_UNAVAILABLE,
                        severity=GapSeverity.CONFLICT,
                        message=(
                            "仅查直达：已查直达组合无法满足硬性条件，"
                            "且要求仅直达，未扩展换乘"
                        ),
                        segment_position=(
                            None if plan_direct_only else direct_only_positions[0]
                        ),
                    )
                )
        coverage_mode = (
            CoverageMode.DIRECT_PLUS_TRANSFER
            if any_hubs_checked
            else CoverageMode.DIRECT_ONLY
        )
        all_segments_direct_only = all(
            segment.constraints.direct_only for segment in ordered_segments
        )
        search_scope = SearchScope(
            coverage_mode=coverage_mode,
            direct_only=plan_direct_only or all_segments_direct_only,
            compare_transfers_requested=compare_transfers,
            expanded_segment_positions=expanded_positions,
            segments=segment_scopes,
            source=source,
            queried_at=queried_at,
            coverage_note=coverage_note(coverage_mode, queried_at, source),
        )
        information_gaps = [
            gap.message
            for gap in gaps
            if gap.severity is GapSeverity.UNVERIFIED
        ]
        recommendation = recommend_trip_plan(
            plan,
            final_evaluations,
            preferences=preferences,
            options_by_segment=final_options_by_position,
            policy=self._policy,
            information_gaps=information_gaps,
            source=source,
        )
        return PlanningResult(
            feasible=feasible,
            conflicts=conflicts,
            unverified=unverified,
            coverage_gaps=gaps,
            search_scope=search_scope,
            source=source,
            queried_at=queried_at,
            disclaimer=planning_disclaimer(source),
            recommendation=recommendation,
        )


__all__ = ["PlanningService", "TrainLookup"]
