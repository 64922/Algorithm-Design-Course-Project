// 正式行程管理 REST 服务：严格解析、camelCase 转换、错误转换与可注入 fetchImpl。
import {parseCanvasData} from './canvasProtocol'
import {
  ApiError,
  requestApi,
  type FetchLike,
} from './conversations'
import {arr, int, keys, nint, nstr, obj, oneOf, str} from './canvasJson'
import type {CanvasData, CanvasPassenger} from './canvas'

export type TripStatus = 'DRAFT' | 'SAVED'
export type TripType = 'ONE_WAY' | 'ROUND_TRIP' | 'MULTI_CITY'

export type TripListItem = {
  id: string
  title: string
  status: TripStatus
  tripType: TripType
  revision: number
  createdAt: string
  updatedAt: string
  originCity: string | null
  destinationCity: string | null
  cities: string[]
  departureDate: string | null
  endDate: string | null
  passengerCount: number
  passengerNames: string[]
  segmentCount: number
  totalPriceFen: number | null
}

export type TripListResult = {
  today: string
  items: TripListItem[]
}

export type TripPlanMeta = {
  id: string
  title: string
  status: TripStatus
  tripType: TripType
  revision: number
  updatedAt: string
  passengers: CanvasPassenger[]
}

export type TripDetail = {
  plan: TripPlanMeta
  revision: number
  canvas: CanvasData
}

export type TripMutationResult = TripDetail & {
  changes: Record<string, unknown>
}

export type CopyTripResult = TripDetail

function fail(label: string): ApiError {
  return new ApiError(`服务返回${label}格式不正确，请稍后重试`, 0, 'INVALID_RESPONSE', true)
}

function dateText(value: unknown, label: string): string {
  const text = str(value, label)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) throw fail(label)
  return text
}

function nDateText(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return dateText(value, label)
}

function timestamp(value: unknown, label: string): string {
  const text = str(value, label)
  if (Number.isNaN(Date.parse(text))) throw fail(label)
  return text
}

const LIST_ITEM_KEYS = [
  'id', 'title', 'status', 'trip_type', 'revision', 'created_at', 'updated_at',
  'origin_city', 'destination_city', 'cities', 'departure_date', 'end_date',
  'passenger_count', 'passenger_names', 'segment_count', 'total_price_fen',
] as const

export function parseTripListItem(value: unknown): TripListItem {
  const raw = obj(value, '行程摘要')
  keys(raw, LIST_ITEM_KEYS, '行程摘要')
  return {
    id: str(raw.id, 'id'),
    title: str(raw.title, 'title'),
    status: oneOf(raw.status, ['DRAFT', 'SAVED'] as const, 'status'),
    tripType: oneOf(raw.trip_type, ['ONE_WAY', 'ROUND_TRIP', 'MULTI_CITY'] as const, 'trip_type'),
    revision: int(raw.revision, 'revision', 1),
    createdAt: timestamp(raw.created_at, 'created_at'),
    updatedAt: timestamp(raw.updated_at, 'updated_at'),
    originCity: nstr(raw.origin_city, 'origin_city'),
    destinationCity: nstr(raw.destination_city, 'destination_city'),
    cities: arr(raw.cities, 'cities').map(item => str(item, 'cities')),
    departureDate: nDateText(raw.departure_date, 'departure_date'),
    endDate: nDateText(raw.end_date, 'end_date'),
    passengerCount: int(raw.passenger_count, 'passenger_count', 1),
    passengerNames: arr(raw.passenger_names, 'passenger_names').map(item =>
      str(item, 'passenger_names'),
    ),
    segmentCount: int(raw.segment_count, 'segment_count', 1),
    totalPriceFen: nint(raw.total_price_fen, 'total_price_fen', 0),
  }
}

export function parseTripList(value: unknown): TripListResult {
  const raw = obj(value, '行程列表')
  keys(raw, ['today', 'items'], '行程列表')
  return {
    today: dateText(raw.today, 'today'),
    items: arr(raw.items, 'items').map(parseTripListItem),
  }
}

const PLAN_KEYS = [
  'id', 'title', 'trip_type', 'status', 'passengers', 'segments', 'hard_budget',
  'preferred_budget', 'constraints', 'revision', 'created_at', 'updated_at',
] as const

export function parseTripPlanMeta(value: unknown): TripPlanMeta {
  const raw = obj(value, '行程计划')
  keys(raw, PLAN_KEYS, '行程计划')
  const passengers = arr(raw.passengers, 'passengers').map((item, index) => {
    const row = obj(item, `passengers[${index}]`)
    keys(row, ['id', 'display_name', 'position'], `passengers[${index}]`)
    return {
      id: str(row.id, `passengers[${index}].id`),
      displayName: str(row.display_name, `passengers[${index}].display_name`),
      position: int(row.position, `passengers[${index}].position`, 1),
    }
  })
  return {
    id: str(raw.id, 'id'),
    title: str(raw.title, 'title'),
    status: oneOf(raw.status, ['DRAFT', 'SAVED'] as const, 'status'),
    tripType: oneOf(raw.trip_type, ['ONE_WAY', 'ROUND_TRIP', 'MULTI_CITY'] as const, 'trip_type'),
    revision: int(raw.revision, 'revision', 1),
    updatedAt: timestamp(raw.updated_at, 'updated_at'),
    passengers,
  }
}

function parseDetailPayload(value: unknown, label: string): TripDetail {
  const raw = obj(value, label)
  keys(raw, ['plan', 'revision', 'canvas'], label)
  const plan = parseTripPlanMeta(raw.plan)
  const revision = int(raw.revision, 'revision', 1)
  if (revision !== plan.revision) throw fail(`${label} revision`)
  let canvas: CanvasData
  try {
    canvas = parseCanvasData(raw.canvas)
  } catch {
    throw fail(`${label} canvas`)
  }
  if (canvas.planId !== plan.id || canvas.revision !== revision) {
    throw fail(`${label} 计划一致性`)
  }
  return {plan, revision, canvas}
}

export function parseTripDetail(value: unknown): TripDetail {
  return parseDetailPayload(value, '计划详情')
}

export function parseTripMutation(
  value: unknown,
  expectedTripId?: string,
): TripMutationResult {
  const raw = obj(value, '计划更新结果')
  keys(raw, ['plan', 'revision', 'changes', 'affected_segments', 'planning', 'canvas'], '计划更新结果')
  if (raw.planning !== null && raw.planning !== undefined) {
    obj(raw.planning, 'planning')
  }
  arr(raw.affected_segments, 'affected_segments').forEach(item => {
    int(item, 'affected_segments', 1)
  })
  const changes = obj(raw.changes, 'changes')
  const detail = parseDetailPayload(
    {plan: raw.plan, revision: raw.revision, canvas: raw.canvas},
    '计划更新结果',
  )
  if (expectedTripId !== undefined && detail.plan.id !== expectedTripId) {
    throw fail('计划标识')
  }
  return {...detail, changes}
}

async function listTripsImpl(
  query: string,
  fetchImpl?: FetchLike,
): Promise<TripListResult> {
  const trimmed = query.trim()
  const suffix = trimmed ? `?q=${encodeURIComponent(trimmed)}` : ''
  const data = await requestApi<unknown>(`/trips${suffix}`, {}, fetchImpl)
  return parseTripList(data)
}

export function listTrips(query = '', fetchImpl?: FetchLike): Promise<TripListResult> {
  return listTripsImpl(query, fetchImpl)
}

export async function getTripDetail(
  tripId: string,
  fetchImpl?: FetchLike,
): Promise<TripDetail> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {},
    fetchImpl,
  )
  return parseTripDetail(data)
}

export async function saveTrip(
  tripId: string,
  expectedRevision: number,
  title?: string,
  fetchImpl?: FetchLike,
): Promise<TripMutationResult> {
  const body: Record<string, unknown> = {expected_revision: expectedRevision, status: 'SAVED'}
  if (title !== undefined) body.title = title
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {method: 'PATCH', body},
    fetchImpl,
  )
  return parseTripMutation(data, tripId)
}

export async function renameTrip(
  tripId: string,
  expectedRevision: number,
  title: string,
  fetchImpl?: FetchLike,
): Promise<TripMutationResult> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {method: 'PATCH', body: {expected_revision: expectedRevision, title}},
    fetchImpl,
  )
  return parseTripMutation(data, tripId)
}

export async function copyTrip(
  tripId: string,
  input: {
    expectedRevision: number
    title?: string
    conversationId?: string
    restoreOriginal?: boolean
  },
  fetchImpl?: FetchLike,
): Promise<CopyTripResult> {
  const body: Record<string, unknown> = {expected_revision: input.expectedRevision}
  if (input.title !== undefined) body.title = input.title
  if (input.conversationId) body.conversation_id = input.conversationId
  if (input.restoreOriginal) body.restore_original = true
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}/copy`,
    {method: 'POST', body},
    fetchImpl,
  )
  return parseDetailPayload(data, '复制计划结果')
}

export async function deleteTrip(
  tripId: string,
  expectedRevision: number,
  fetchImpl?: FetchLike,
): Promise<void> {
  await requestApi<void>(
    `/trips/${encodeURIComponent(tripId)}?expected_revision=${expectedRevision}`,
    {method: 'DELETE'},
    fetchImpl,
  )
}

export type TripErrorKind = 'conflict' | 'validation' | 'not_found' | 'network' | 'unknown'

export function tripErrorKind(error: unknown): TripErrorKind {
  if (!(error instanceof ApiError)) return 'unknown'
  if (error.status === 409 && error.code === 'REVISION_CONFLICT') return 'conflict'
  if (error.status === 422) return 'validation'
  if (error.status === 404) return 'not_found'
  if (error.status === 0 || error.retryable) return 'network'
  return 'unknown'
}

export function tripErrorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}
