// 画布内嵌对比数据（CanvasData.comparison）严格解析：拒绝未知字段、非法枚举与损坏数字。
import {ApiError} from './conversations'

type JsonObject = Record<string, unknown>

export type ComparisonProfile = 'COMPREHENSIVE' | 'ECONOMY' | 'TIME' | 'COMFORT'
export type ComparisonStatus = 'RECOMMENDED' | 'NO_SOLUTION' | 'INSUFFICIENT_INFORMATION'
export type RecommendationTag =
  | 'COMPREHENSIVE'
  | 'ECONOMY'
  | 'TIME'
  | 'COMFORT'
  | 'CHEAPEST'
  | 'FASTEST'
  | 'ALTERNATIVE'
export type ComparisonStation = {stationCode: string; name: string; city: string}
export type ComparisonLeg = {
  position: number
  candidateId: string
  trainNumber: string
  trainType: string
  originStation: ComparisonStation
  destinationStation: ComparisonStation
  departureAt: string
  arrivalAt: string
  durationMinutes: number
  seatType: string
  seatTypeName: string
  priceFen: number | null
  availability: string
  remaining: number | null
  source: string
  queriedAt: string
}
export type ComparisonSegment = {
  position: number
  originCity: string
  destinationCity: string
  departureDate: string
  legs: ComparisonLeg[]
}
export type ComparisonDimension = {
  dimension: string
  utility: number
  weightPercent: number
  weightedPoints: number
}
export type ComparisonScoreBreakdown = {
  profile: ComparisonProfile
  totalScore: number
  dimensions: ComparisonDimension[]
}
export type ComparisonReason = {code: string; message: string}
export type ComparisonCondition = {
  kind: string
  segmentPosition: number | null
  requirement: string
  matched: boolean
  evidence: string
}
export type ComparisonSuggestion = {
  message: string
  changedConditionCount: number
  unitSummaries: string[]
}
export type ComparisonRelaxation = {
  dataSufficient: boolean
  minimumBudgetIncrementFen: number | null
  minimumTimeAdjustmentMinutes: number | null
  budgetIncrementDisplay: string | null
  timeAdjustmentDisplay: string | null
  suggestions: ComparisonSuggestion[]
  notes: string[]
}
export type ComparisonOption = {
  optionId: string
  tags: RecommendationTag[]
  totalPriceFen: number | null
  perPassengerTotalFen: number | null
  totalTravelMinutes: number | null
  transferCount: number
  comprehensiveScore: number
  profileScore: number
  priceDifferenceFen: number
  durationDifferenceMinutes: number
  scoreBreakdowns: ComparisonScoreBreakdown[]
  reasons: ComparisonReason[]
  conditions: ComparisonCondition[]
  segments: ComparisonSegment[]
  adoptable: boolean
  unavailableReason: string | null
}
export type CanvasComparison = {
  resultSetId: string
  planId: string
  revision: number
  profile: ComparisonProfile
  status: ComparisonStatus
  feasibleCount: number
  paretoOptionIds: string[]
  options: ComparisonOption[]
  relaxation: ComparisonRelaxation | null
  informationGaps: string[]
  notes: string[]
  disclaimer: string
  source: string
  queriedAt: string
  expiresAt: string
  adoptable: boolean
  unavailableReason: string | null
}

const PROFILES = ['COMPREHENSIVE', 'ECONOMY', 'TIME', 'COMFORT'] as const
const STATUSES = ['RECOMMENDED', 'NO_SOLUTION', 'INSUFFICIENT_INFORMATION'] as const
const TAGS = [
  'COMPREHENSIVE', 'ECONOMY', 'TIME', 'COMFORT', 'CHEAPEST', 'FASTEST', 'ALTERNATIVE',
] as const
const DIMENSIONS = [
  'PRICE', 'DURATION', 'TIME_MATCH', 'TRANSFER_CONVENIENCE', 'TRAIN_SEAT_MATCH',
] as const

function invalid(message: string): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}
function obj(value: unknown, label: string): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid(`服务返回${label}格式不正确，请稍后重试`)
  }
  return value as JsonObject
}
function keys(value: JsonObject, allowed: readonly string[], label: string): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw invalid(`服务返回${label}包含未知字段 ${key}`)
  }
}
function str(value: unknown, label: string): string {
  if (typeof value !== 'string') throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}
function nstr(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return str(value, label)
}
function bool(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}
function arr(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}
function num(value: unknown, label: string, min = -Infinity, max = Infinity): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}
function int(value: unknown, label: string, min = -Infinity): number {
  const parsed = num(value, label, min)
  if (!Number.isInteger(parsed)) throw invalid(`服务返回字段 ${label} 格式不正确`)
  return parsed
}
function nint(value: unknown, label: string, min = -Infinity): number | null {
  if (value === null || value === undefined) return null
  return int(value, label, min)
}
function oneOf<T extends string>(value: unknown, values: readonly T[], label: string): T {
  const text = str(value, label)
  if (!values.includes(text as T)) throw invalid(`服务返回字段 ${label} 枚举不合法`)
  return text as T
}

function parseStation(value: unknown, label: string): ComparisonStation {
  const raw = obj(value, label)
  keys(raw, ['station_code', 'name', 'city'], label)
  return {
    stationCode: str(raw.station_code, `${label}.station_code`),
    name: str(raw.name, `${label}.name`),
    city: str(raw.city, `${label}.city`),
  }
}

function parseLeg(value: unknown, label: string): ComparisonLeg {
  const raw = obj(value, label)
  keys(
    raw,
    [
      'position', 'candidate_id', 'train_number', 'train_type', 'origin_station',
      'destination_station', 'departure_at', 'arrival_at', 'duration_minutes',
      'seat_type', 'seat_type_name', 'price_fen', 'availability', 'remaining',
      'source', 'queried_at',
    ],
    label,
  )
  return {
    position: int(raw.position, `${label}.position`, 1),
    candidateId: str(raw.candidate_id, `${label}.candidate_id`),
    trainNumber: str(raw.train_number, `${label}.train_number`),
    trainType: str(raw.train_type, `${label}.train_type`),
    originStation: parseStation(raw.origin_station, `${label}.origin_station`),
    destinationStation: parseStation(raw.destination_station, `${label}.destination_station`),
    departureAt: str(raw.departure_at, `${label}.departure_at`),
    arrivalAt: str(raw.arrival_at, `${label}.arrival_at`),
    durationMinutes: int(raw.duration_minutes, `${label}.duration_minutes`, 0),
    seatType: str(raw.seat_type, `${label}.seat_type`),
    seatTypeName: str(raw.seat_type_name, `${label}.seat_type_name`),
    priceFen: nint(raw.price_fen, `${label}.price_fen`, 0),
    availability: str(raw.availability, `${label}.availability`),
    remaining: nint(raw.remaining, `${label}.remaining`, 0),
    source: str(raw.source, `${label}.source`),
    queriedAt: str(raw.queried_at, `${label}.queried_at`),
  }
}

function parseSegment(value: unknown, label: string): ComparisonSegment {
  const raw = obj(value, label)
  keys(raw, ['position', 'origin_city', 'destination_city', 'departure_date', 'legs'], label)
  const legs = arr(raw.legs, `${label}.legs`).map((item, index) =>
    parseLeg(item, `${label}.legs[${index}]`),
  )
  if (legs.length < 1 || legs.length > 2) {
    throw invalid(`服务返回字段 ${label}.legs 数量不合法`)
  }
  const departureDate = str(raw.departure_date, `${label}.departure_date`)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(departureDate)) {
    throw invalid(`服务返回字段 ${label}.departure_date 格式不正确`)
  }
  return {
    position: int(raw.position, `${label}.position`, 1),
    originCity: str(raw.origin_city, `${label}.origin_city`),
    destinationCity: str(raw.destination_city, `${label}.destination_city`),
    departureDate,
    legs,
  }
}

function parseDimension(value: unknown, label: string): ComparisonDimension {
  const raw = obj(value, label)
  keys(
    raw,
    ['dimension', 'utility', 'weight_percent', 'weighted_points', 'formula', 'explanation', 'evidence'],
    label,
  )
  str(raw.formula, `${label}.formula`)
  str(raw.explanation, `${label}.explanation`)
  arr(raw.evidence, `${label}.evidence`).forEach((item, index) =>
    str(item, `${label}.evidence[${index}]`),
  )
  return {
    dimension: oneOf(raw.dimension, DIMENSIONS, `${label}.dimension`),
    utility: num(raw.utility, `${label}.utility`, 0, 1),
    weightPercent: int(raw.weight_percent, `${label}.weight_percent`, 0),
    weightedPoints: num(raw.weighted_points, `${label}.weighted_points`, 0, 100),
  }
}

function parseBreakdown(value: unknown, label: string): ComparisonScoreBreakdown {
  const raw = obj(value, label)
  keys(raw, ['profile', 'dimensions', 'total_score', 'normalization_ranges'], label)
  const dimensions = arr(raw.dimensions, `${label}.dimensions`).map((item, index) =>
    parseDimension(item, `${label}.dimensions[${index}]`),
  )
  if (dimensions.length !== 5) {
    throw invalid(`服务返回字段 ${label}.dimensions 必须包含五个维度`)
  }
  arr(raw.normalization_ranges, `${label}.normalization_ranges`).forEach((item, index) => {
    const rangeLabel = `${label}.normalization_ranges[${index}]`
    const range = obj(item, rangeLabel)
    keys(range, ['dimension', 'min_value', 'max_value', 'constant', 'formula'], rangeLabel)
    oneOf(range.dimension, DIMENSIONS, `${rangeLabel}.dimension`)
    nint(range.min_value, `${rangeLabel}.min_value`)
    nint(range.max_value, `${rangeLabel}.max_value`)
    bool(range.constant, `${rangeLabel}.constant`)
    str(range.formula, `${rangeLabel}.formula`)
  })
  return {
    profile: oneOf(raw.profile, PROFILES, `${label}.profile`),
    totalScore: num(raw.total_score, `${label}.total_score`, 0, 100),
    dimensions,
  }
}

function parseReason(value: unknown, label: string): ComparisonReason {
  const raw = obj(value, label)
  keys(raw, ['code', 'message'], label)
  return {
    code: str(raw.code, `${label}.code`),
    message: str(raw.message, `${label}.message`),
  }
}

function parseCondition(value: unknown, label: string): ComparisonCondition {
  const raw = obj(value, label)
  keys(raw, ['kind', 'segment_position', 'requirement', 'matched', 'evidence'], label)
  return {
    kind: str(raw.kind, `${label}.kind`),
    segmentPosition: nint(raw.segment_position, `${label}.segment_position`, 1),
    requirement: str(raw.requirement, `${label}.requirement`),
    matched: bool(raw.matched, `${label}.matched`),
    evidence: str(raw.evidence, `${label}.evidence`),
  }
}

function parseRelaxation(value: unknown, label: string): ComparisonRelaxation | null {
  if (value === null || value === undefined) return null
  const raw = obj(value, label)
  keys(
    raw,
    [
      'data_sufficient', 'suggestions', 'minimum_budget_increment_fen',
      'minimum_time_adjustment_minutes', 'budget_increment_display',
      'time_adjustment_display', 'notes',
    ],
    label,
  )
  const suggestions = arr(raw.suggestions, `${label}.suggestions`).map((item, index) => {
    const suggestionLabel = `${label}.suggestions[${index}]`
    const suggestion = obj(item, suggestionLabel)
    keys(
      suggestion,
      [
        'changed_condition_count', 'changes', 'unit_summaries',
        'resulting_feasible_option_ids', 'message',
      ],
      suggestionLabel,
    )
    arr(suggestion.changes, `${suggestionLabel}.changes`).forEach((changeItem, changeIndex) => {
      const changeLabel = `${suggestionLabel}.changes[${changeIndex}]`
      const change = obj(changeItem, changeLabel)
      keys(
        change,
        [
          'kind', 'unit', 'delta', 'field', 'segment_position',
          'previous_value', 'relaxed_value', 'message',
        ],
        changeLabel,
      )
      str(change.kind, `${changeLabel}.kind`)
      str(change.unit, `${changeLabel}.unit`)
      int(change.delta, `${changeLabel}.delta`, 1)
      str(change.field, `${changeLabel}.field`)
      nint(change.segment_position, `${changeLabel}.segment_position`, 1)
      str(change.previous_value, `${changeLabel}.previous_value`)
      str(change.relaxed_value, `${changeLabel}.relaxed_value`)
      str(change.message, `${changeLabel}.message`)
    })
    arr(suggestion.resulting_feasible_option_ids, `${suggestionLabel}.resulting_feasible_option_ids`)
      .forEach((id, idIndex) => str(id, `${suggestionLabel}.resulting_feasible_option_ids[${idIndex}]`))
    return {
      message: str(suggestion.message, `${suggestionLabel}.message`),
      changedConditionCount: int(
        suggestion.changed_condition_count,
        `${suggestionLabel}.changed_condition_count`,
        1,
      ),
      unitSummaries: arr(suggestion.unit_summaries, `${suggestionLabel}.unit_summaries`).map(
        (item, index) => str(item, `${suggestionLabel}.unit_summaries[${index}]`),
      ),
    }
  })
  return {
    dataSufficient: bool(raw.data_sufficient, `${label}.data_sufficient`),
    suggestions,
    minimumBudgetIncrementFen: nint(
      raw.minimum_budget_increment_fen,
      `${label}.minimum_budget_increment_fen`,
      0,
    ),
    minimumTimeAdjustmentMinutes: nint(
      raw.minimum_time_adjustment_minutes,
      `${label}.minimum_time_adjustment_minutes`,
      0,
    ),
    budgetIncrementDisplay: nstr(raw.budget_increment_display, `${label}.budget_increment_display`),
    timeAdjustmentDisplay: nstr(
      raw.time_adjustment_display,
      `${label}.time_adjustment_display`,
    ),
    notes: arr(raw.notes, `${label}.notes`).map((item, index) =>
      str(item, `${label}.notes[${index}]`),
    ),
  }
}

function parseOption(value: unknown, label: string): ComparisonOption {
  const raw = obj(value, label)
  keys(
    raw,
    [
      'option_id', 'tags', 'total_price_fen', 'per_passenger_total_fen',
      'total_travel_minutes', 'transfer_count', 'comprehensive_score', 'profile_score',
      'price_difference_fen', 'duration_difference_minutes', 'score_breakdowns',
      'reasons', 'conditions', 'segments', 'adoptable', 'unavailable_reason',
    ],
    label,
  )
  const segments = arr(raw.segments, `${label}.segments`).map((item, index) =>
    parseSegment(item, `${label}.segments[${index}]`),
  )
  if (!segments.length) throw invalid(`服务返回字段 ${label}.segments 不能为空`)
  return {
    optionId: str(raw.option_id, `${label}.option_id`),
    tags: arr(raw.tags, `${label}.tags`).map((item, index) =>
      oneOf(item, TAGS, `${label}.tags[${index}]`),
    ),
    totalPriceFen: nint(raw.total_price_fen, `${label}.total_price_fen`, 0),
    perPassengerTotalFen: nint(raw.per_passenger_total_fen, `${label}.per_passenger_total_fen`, 0),
    totalTravelMinutes: nint(raw.total_travel_minutes, `${label}.total_travel_minutes`, 0),
    transferCount: int(raw.transfer_count, `${label}.transfer_count`, 0),
    comprehensiveScore: num(raw.comprehensive_score, `${label}.comprehensive_score`, 0, 100),
    profileScore: num(raw.profile_score, `${label}.profile_score`, 0, 100),
    priceDifferenceFen: int(raw.price_difference_fen, `${label}.price_difference_fen`),
    durationDifferenceMinutes: int(
      raw.duration_difference_minutes,
      `${label}.duration_difference_minutes`,
    ),
    scoreBreakdowns: arr(raw.score_breakdowns, `${label}.score_breakdowns`).map((item, index) =>
      parseBreakdown(item, `${label}.score_breakdowns[${index}]`),
    ),
    reasons: arr(raw.reasons, `${label}.reasons`).map((item, index) =>
      parseReason(item, `${label}.reasons[${index}]`),
    ),
    conditions: arr(raw.conditions, `${label}.conditions`).map((item, index) =>
      parseCondition(item, `${label}.conditions[${index}]`),
    ),
    segments,
    adoptable: bool(raw.adoptable, `${label}.adoptable`),
    unavailableReason: nstr(raw.unavailable_reason, `${label}.unavailable_reason`),
  }
}

export function parseComparison(value: unknown, label = 'comparison'): CanvasComparison | null {
  if (value === null || value === undefined) return null
  const raw = obj(value, label)
  keys(
    raw,
    [
      'result_set_id', 'plan_id', 'revision', 'profile', 'status', 'feasible_count',
      'pareto_option_ids', 'options', 'relaxation', 'information_gaps', 'notes',
      'disclaimer', 'source', 'queried_at', 'expires_at', 'adoptable',
      'unavailable_reason',
    ],
    label,
  )
  const options = arr(raw.options, `${label}.options`).map((item, index) =>
    parseOption(item, `${label}.options[${index}]`),
  )
  if (options.length > 3) throw invalid(`服务返回字段 ${label}.options 最多包含三项`)
  return {
    resultSetId: str(raw.result_set_id, `${label}.result_set_id`),
    planId: str(raw.plan_id, `${label}.plan_id`),
    revision: int(raw.revision, `${label}.revision`, 1),
    profile: oneOf(raw.profile, PROFILES, `${label}.profile`),
    status: oneOf(raw.status, STATUSES, `${label}.status`),
    feasibleCount: int(raw.feasible_count, `${label}.feasible_count`, 0),
    paretoOptionIds: arr(raw.pareto_option_ids, `${label}.pareto_option_ids`).map((item, index) =>
      str(item, `${label}.pareto_option_ids[${index}]`),
    ),
    options,
    relaxation: parseRelaxation(raw.relaxation, `${label}.relaxation`),
    informationGaps: arr(raw.information_gaps, `${label}.information_gaps`).map((item, index) =>
      str(item, `${label}.information_gaps[${index}]`),
    ),
    notes: arr(raw.notes, `${label}.notes`).map((item, index) =>
      str(item, `${label}.notes[${index}]`),
    ),
    disclaimer: str(raw.disclaimer, `${label}.disclaimer`),
    source: str(raw.source, `${label}.source`),
    queriedAt: str(raw.queried_at, `${label}.queried_at`),
    expiresAt: str(raw.expires_at, `${label}.expires_at`),
    adoptable: bool(raw.adoptable, `${label}.adoptable`),
    unavailableReason: nstr(raw.unavailable_reason, `${label}.unavailable_reason`),
  }
}

export {invalid as comparisonInvalid}
