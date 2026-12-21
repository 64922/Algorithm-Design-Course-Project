// 正式画布协议服务：CanvasData 严格解析、REST 修改/读取、会话状态恢复与版本门控。
import {ApiError, requestApi, type FetchLike} from './conversations'

type JsonObject = Record<string, unknown>

export type CanvasBudget = {
  amountFen: number
  scope: 'TRIP_TOTAL' | 'TRIP_PER_PERSON' | 'SEGMENT_TOTAL' | 'SEGMENT_PER_PERSON'
  segmentPosition: number | null
}

export type CanvasPassenger = {id: string; displayName: string; position: number}
export type CanvasStation = {stationCode: string; name: string; city: string}
export type CanvasLocation = {
  kind: 'CITY' | 'STATION'
  city: string
  stationCode: string | null
  stationName: string | null
}
export type CanvasStop = {
  sequence: number
  stationName: string
  stationCode: string | null
  dayOffset: number
  arrivalAt: string | null
  departureAt: string | null
}
export type CanvasLeg = {
  position: number
  candidateId: string
  trainNumber: string
  trainType: string
  originStation: CanvasStation
  destinationStation: CanvasStation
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
  stops: CanvasStop[] | null
}
export type CanvasOption = {
  optionId: string
  totalPriceFen: number | null
  totalTravelMinutes: number | null
  transferCount: number
  tags: string[]
}
export type CanvasConflict = {
  code: string
  message: string
  segmentPosition: number | null
  legPosition: number | null
}
export type CanvasGap = {
  code: string
  severity: string
  message: string
  segmentPosition: number | null
}
export type CanvasSegment = {
  position: number
  origin: CanvasLocation
  destination: CanvasLocation
  departureDate: string
  constraints: Record<string, unknown>
  legs: CanvasLeg[]
  options: CanvasOption[]
  costFen: number | null
}
export type CanvasData = {
  planId: string
  revision: number
  title: string
  tripType: string
  status: string
  passengers: CanvasPassenger[]
  hardBudget: CanvasBudget | null
  preferredBudget: CanvasBudget | null
  constraints: {directOnly: boolean}
  segments: CanvasSegment[]
  totalPriceFen: number | null
  perPassengerFen: number | null
  totalTravelMinutes: number | null
  budgetDifferenceFen: number | null
  source: string
  queriedAt: string
  coverageNote: string
  disclaimer: string
  conflicts: CanvasConflict[]
  pending: CanvasConflict[]
  coverageGaps: CanvasGap[]
  recommendedOptionIds: string[]
  selectedOptionId: string | null
  resultSetId: string | null
  searchScope: Record<string, unknown> | null
}

function invalid(message = '服务返回画布数据格式不正确，请稍后重试'): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}

function obj(value: unknown, label = '画布'): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid(`服务返回${label}格式不正确，请稍后重试`)
  }
  return value as JsonObject
}

function str(value: unknown, label: string): string {
  if (typeof value !== 'string') throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}

function nstr(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return str(value, label)
}

function int(value: unknown, label: string, min = 0): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < min) {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}

function nint(value: unknown, label: string, min = 0): number | null {
  if (value === null || value === undefined) return null
  return int(value, label, min)
}

function arr(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) throw invalid(`服务返回字段 ${label} 格式不正确`)
  return value
}

function keys(value: JsonObject, allowed: readonly string[], label: string): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw invalid(`服务返回${label}包含未知字段 ${key}`)
  }
}

function oneOf<T extends string>(value: unknown, values: readonly T[], label: string): T {
  const text = str(value, label)
  if (!values.includes(text as T)) throw invalid(`服务返回字段 ${label} 枚举不合法`)
  return text as T
}

const BUDGET_SCOPES = [
  'TRIP_TOTAL',
  'TRIP_PER_PERSON',
  'SEGMENT_TOTAL',
  'SEGMENT_PER_PERSON',
] as const

function parseStation(value: unknown, label: string): CanvasStation {
  const raw = obj(value, label)
  keys(raw, ['station_code', 'name', 'city'], label)
  return {
    stationCode: str(raw.station_code, `${label}.station_code`),
    name: str(raw.name, `${label}.name`),
    city: str(raw.city, `${label}.city`),
  }
}

function parseLocation(value: unknown, label: string): CanvasLocation {
  const raw = obj(value, label)
  keys(raw, ['kind', 'city', 'station_code', 'station_name'], label)
  return {
    kind: oneOf(raw.kind, ['CITY', 'STATION'] as const, `${label}.kind`),
    city: str(raw.city, `${label}.city`),
    stationCode: nstr(raw.station_code, `${label}.station_code`),
    stationName: nstr(raw.station_name, `${label}.station_name`),
  }
}

function parseStop(value: unknown, label: string): CanvasStop {
  const raw = obj(value, label)
  keys(
    raw,
    ['sequence', 'station_name', 'station_code', 'day_offset', 'arrival_at', 'departure_at'],
    label,
  )
  return {
    sequence: int(raw.sequence, `${label}.sequence`, 1),
    stationName: str(raw.station_name, `${label}.station_name`),
    stationCode: nstr(raw.station_code, `${label}.station_code`),
    dayOffset: int(raw.day_offset, `${label}.day_offset`, 0),
    arrivalAt: nstr(raw.arrival_at, `${label}.arrival_at`),
    departureAt: nstr(raw.departure_at, `${label}.departure_at`),
  }
}

function parseLeg(value: unknown, label: string): CanvasLeg {
  const raw = obj(value, label)
  keys(
    raw,
    [
      'position', 'candidate_id', 'train_number', 'train_type', 'origin_station',
      'destination_station', 'departure_at', 'arrival_at', 'duration_minutes',
      'seat_type', 'seat_type_name', 'price_fen', 'availability', 'remaining',
      'source', 'queried_at', 'stops',
    ],
    label,
  )
  let stops: CanvasStop[] | null = null
  if (raw.stops !== null && raw.stops !== undefined) {
    stops = arr(raw.stops, `${label}.stops`).map((item, index) =>
      parseStop(item, `${label}.stops[${index}]`),
    )
  }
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
    stops,
  }
}

function parseOption(value: unknown, label: string): CanvasOption {
  const raw = obj(value, label)
  keys(
    raw,
    ['option_id', 'total_price_fen', 'total_travel_minutes', 'transfer_count', 'tags'],
    label,
  )
  return {
    optionId: str(raw.option_id, `${label}.option_id`),
    totalPriceFen: nint(raw.total_price_fen, `${label}.total_price_fen`, 0),
    totalTravelMinutes: nint(raw.total_travel_minutes, `${label}.total_travel_minutes`, 0),
    transferCount: int(raw.transfer_count, `${label}.transfer_count`, 0),
    tags: raw.tags === undefined ? [] : arr(raw.tags, `${label}.tags`).map(it => str(it, `${label}.tags`)),
  }
}

function parseSegment(value: unknown, label: string): CanvasSegment {
  const raw = obj(value, label)
  keys(
    raw,
    ['position', 'origin', 'destination', 'departure_date', 'constraints', 'legs', 'options', 'cost_fen'],
    label,
  )
  const departureDate = str(raw.departure_date, `${label}.departure_date`)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(departureDate)) {
    throw invalid(`服务返回字段 ${label}.departure_date 格式不正确`)
  }
  return {
    position: int(raw.position, `${label}.position`, 1),
    origin: parseLocation(raw.origin, `${label}.origin`),
    destination: parseLocation(raw.destination, `${label}.destination`),
    departureDate,
    constraints: obj(raw.constraints, `${label}.constraints`),
    legs: arr(raw.legs, `${label}.legs`).map((item, index) =>
      parseLeg(item, `${label}.legs[${index}]`),
    ),
    options: arr(raw.options, `${label}.options`).map((item, index) =>
      parseOption(item, `${label}.options[${index}]`),
    ),
    costFen: nint(raw.cost_fen, `${label}.cost_fen`, 0),
  }
}

function parseBudget(value: unknown, label: string): CanvasBudget | null {
  if (value === null || value === undefined) return null
  const raw = obj(value, label)
  keys(raw, ['amount_fen', 'scope', 'segment_position'], label)
  return {
    amountFen: int(raw.amount_fen, `${label}.amount_fen`, 0),
    scope: oneOf(raw.scope, BUDGET_SCOPES, `${label}.scope`),
    segmentPosition: nint(raw.segment_position, `${label}.segment_position`, 1),
  }
}

function parseIssue(value: unknown, label: string): CanvasConflict {
  const raw = obj(value, label)
  keys(raw, ['code', 'message', 'segment_position', 'leg_position'], label)
  return {
    code: str(raw.code, `${label}.code`),
    message: str(raw.message, `${label}.message`),
    segmentPosition: nint(raw.segment_position, `${label}.segment_position`, 1),
    legPosition: nint(raw.leg_position, `${label}.leg_position`, 1),
  }
}

const ROOT_KEYS = [
  'plan_id', 'revision', 'title', 'trip_type', 'status', 'passengers',
  'hard_budget', 'preferred_budget', 'constraints', 'segments', 'total_price_fen',
  'per_passenger_fen', 'total_travel_minutes', 'budget_difference_fen', 'source',
  'queried_at', 'coverage_note', 'disclaimer', 'conflicts', 'pending',
  'coverage_gaps', 'recommended_option_ids', 'selected_option_id', 'result_set_id',
  'search_scope',
] as const

export function parseCanvasData(value: unknown): CanvasData {
  const raw = obj(value)
  keys(raw, ROOT_KEYS, '画布')
  const constraintsRaw = obj(raw.constraints, 'constraints')
  keys(constraintsRaw, ['direct_only'], 'constraints')
  if (typeof constraintsRaw.direct_only !== 'boolean') {
    throw invalid('服务返回字段 constraints.direct_only 格式不正确')
  }
  return {
    planId: str(raw.plan_id, 'plan_id'),
    revision: int(raw.revision, 'revision', 1),
    title: str(raw.title, 'title'),
    tripType: str(raw.trip_type, 'trip_type'),
    status: str(raw.status, 'status'),
    passengers: arr(raw.passengers, 'passengers').map((item, index) => {
      const row = obj(item, `passengers[${index}]`)
      keys(row, ['id', 'display_name', 'position'], `passengers[${index}]`)
      return {
        id: str(row.id, `passengers[${index}].id`),
        displayName: str(row.display_name, `passengers[${index}].display_name`),
        position: int(row.position, `passengers[${index}].position`, 1),
      }
    }),
    hardBudget: parseBudget(raw.hard_budget, 'hard_budget'),
    preferredBudget: parseBudget(raw.preferred_budget, 'preferred_budget'),
    constraints: {directOnly: constraintsRaw.direct_only},
    segments: arr(raw.segments, 'segments').map((item, index) =>
      parseSegment(item, `segments[${index}]`),
    ),
    totalPriceFen: nint(raw.total_price_fen, 'total_price_fen', 0),
    perPassengerFen: nint(raw.per_passenger_fen, 'per_passenger_fen', 0),
    totalTravelMinutes: nint(raw.total_travel_minutes, 'total_travel_minutes', 0),
    budgetDifferenceFen: nint(
      raw.budget_difference_fen,
      'budget_difference_fen',
      -1_000_000_000,
    ),
    source: str(raw.source, 'source'),
    queriedAt: str(raw.queried_at, 'queried_at'),
    coverageNote: str(raw.coverage_note, 'coverage_note'),
    disclaimer: str(raw.disclaimer, 'disclaimer'),
    conflicts: arr(raw.conflicts, 'conflicts').map((item, index) =>
      parseIssue(item, `conflicts[${index}]`),
    ),
    pending: arr(raw.pending, 'pending').map((item, index) =>
      parseIssue(item, `pending[${index}]`),
    ),
    coverageGaps: arr(raw.coverage_gaps, 'coverage_gaps').map((item, index) => {
      const row = obj(item, `coverage_gaps[${index}]`)
      keys(
        row,
        ['code', 'severity', 'message', 'segment_position', 'station_code'],
        `coverage_gaps[${index}]`,
      )
      return {
        code: str(row.code, `coverage_gaps[${index}].code`),
        severity: str(row.severity, `coverage_gaps[${index}].severity`),
        message: str(row.message, `coverage_gaps[${index}].message`),
        segmentPosition: nint(
          row.segment_position,
          `coverage_gaps[${index}].segment_position`,
          1,
        ),
      }
    }),
    recommendedOptionIds: arr(raw.recommended_option_ids, 'recommended_option_ids').map(
      item => str(item, 'recommended_option_ids'),
    ),
    selectedOptionId: nstr(raw.selected_option_id, 'selected_option_id'),
    resultSetId: nstr(raw.result_set_id, 'result_set_id'),
    searchScope:
      raw.search_scope === null || raw.search_scope === undefined
        ? null
        : obj(raw.search_scope, 'search_scope'),
  }
}

export function tryParseCanvasData(value: unknown): CanvasData | null {
  try {
    return parseCanvasData(value)
  } catch {
    return null
  }
}

export function tryParseCanvasUpdatedPayload(payload: unknown): CanvasData | null {
  try {
    const raw = obj(payload, 'canvas.updated')
    const planId = str(raw.plan_id, 'plan_id')
    const revision = int(raw.revision, 'revision', 1)
    const canvas = parseCanvasData(raw.canvas)
    if (canvas.planId !== planId || canvas.revision !== revision) return null
    return canvas
  } catch {
    return null
  }
}

export class CanvasRevisionGate {
  private readonly maxByPlan = new Map<string, number>()

  maxRevision(planId: string): number {
    return this.maxByPlan.get(planId) ?? 0
  }

  accept(canvas: CanvasData): boolean {
    if (canvas.revision <= this.maxRevision(canvas.planId)) return false
    this.maxByPlan.set(canvas.planId, canvas.revision)
    return true
  }

  note(canvas: CanvasData): void {
    if (canvas.revision > this.maxRevision(canvas.planId)) {
      this.maxByPlan.set(canvas.planId, canvas.revision)
    }
  }

  clear(): void {
    this.maxByPlan.clear()
  }
}

export type TripCanvasResponse = {revision: number; canvas: CanvasData | null}

export async function getTrip(
  tripId: string,
  fetchImpl?: FetchLike,
): Promise<TripCanvasResponse> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {},
    fetchImpl,
  )
  const raw = obj(data, '计划')
  const revision = int(raw.revision, 'revision', 1)
  const canvas = tryParseCanvasData(raw.canvas)
  return {revision, canvas}
}

export type CanvasModifyResult = {
  revision: number
  changes: Record<string, unknown>
  affectedSegments: number[]
  canvas: CanvasData | null
}

export async function modifyTrip(
  tripId: string,
  input: {expectedRevision: number; changes: Record<string, unknown>},
  fetchImpl?: FetchLike,
): Promise<CanvasModifyResult> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {
      method: 'PATCH',
      body: {expected_revision: input.expectedRevision, changes: input.changes},
    },
    fetchImpl,
  )
  const raw = obj(data, '计划修改结果')
  return {
    revision: int(raw.revision, 'revision', 1),
    changes: obj(raw.changes, 'changes'),
    affectedSegments: arr(raw.affected_segments, 'affected_segments').map(item =>
      int(item, 'affected_segments', 1),
    ),
    canvas: tryParseCanvasData(raw.canvas),
  }
}

export type ConversationCanvasState = {
  canvas: CanvasData | null
  activePlan: {tripId: string; revision: number} | null
}

export async function getConversationCanvas(
  conversationId: string,
  fetchImpl?: FetchLike,
): Promise<ConversationCanvasState> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(conversationId)}`,
    {},
    fetchImpl,
  )
  const raw = obj(data, '会话')
  const state = obj(raw.state, '会话状态')
  const focus = obj(state.focus, '会话状态焦点')
  let activePlan: ConversationCanvasState['activePlan'] = null
  if (typeof focus.active_plan === 'object' && focus.active_plan !== null) {
    const plan = focus.active_plan as JsonObject
    if (
      typeof plan.trip_id === 'string' &&
      typeof plan.revision === 'number' &&
      Number.isInteger(plan.revision) &&
      plan.revision >= 1
    ) {
      activePlan = {tripId: plan.trip_id, revision: plan.revision}
    }
  }
  return {canvas: tryParseCanvasData(focus.last_canvas), activePlan}
}

export function sourceLabel(source: string): string {
  if (source === 'LOCAL_SIMULATED') return '本地模拟'
  if (source === 'ONLINE_JISU') return '在线查询'
  return source || '来源未知'
}

export function formatYuan(fen: number): string {
  if (fen % 100 === 0) return `¥${fen / 100}`
  return `¥${(fen / 100).toFixed(2)}`
}
