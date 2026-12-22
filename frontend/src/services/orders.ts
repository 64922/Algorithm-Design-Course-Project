// 正式订单只读服务：严格解析、camelCase 转换、错误转换与可注入 fetchImpl。
import {arr, int, keys, nint, nstr, obj, oneOf, str} from './canvasJson'
import {ApiError, requestApi, type FetchLike} from './conversations'

export type OrderStatus = 'ISSUED' | 'PARTIALLY_REFUNDED' | 'REFUNDED' | 'COMPLETED'
export type TicketStatus = 'ISSUED' | 'REFUNDED' | 'CHANGED' | 'COMPLETED'
const ORDER_STATUSES = ['ISSUED', 'PARTIALLY_REFUNDED', 'REFUNDED', 'COMPLETED'] as const
const TICKET_STATUSES = ['ISSUED', 'REFUNDED', 'CHANGED', 'COMPLETED'] as const
const TRAIN_TYPES = ['G', 'D', 'C', 'Z', 'T', 'K', 'OTHER'] as const
const SEAT_TYPES = [
  'BUSINESS_CLASS', 'FIRST_CLASS', 'SECOND_CLASS', 'SOFT_SLEEPER',
  'HARD_SLEEPER', 'HARD_SEAT', 'NO_SEAT',
] as const
const SOURCES = ['LOCAL_SIMULATED', 'ONLINE_JISU'] as const

export type OrderStation = {id: string; stationCode: string; name: string; city: string}

export type OrderSummary = {
  orderId: string
  orderNumber: string
  status: OrderStatus
  createdAt: string
  tripId: string | null
  title: string
  routeCities: string[]
  departureDate: string | null
  endDate: string | null
  passengerNames: string[]
  ticketCount: number
  totalAmountFen: number
}

export type OrderTicket = {
  ticketId: string
  orderId: string
  passengerId: string
  passengerName: string
  passengerPosition: number
  status: TicketStatus
  priceFen: number
  issuedAt: string
  replacesTicketId: string | null
  tripId: string | null
  tripTitle: string
  segmentPosition: number
  legPosition: number
  candidateId: string
  trainNumber: string
  trainType: string
  originStation: OrderStation
  destinationStation: OrderStation
  departureAt: string
  arrivalAt: string
  durationMinutes: number
  seatType: string
  source: string
  queriedAt: string
}

export type OrderEvent = {
  eventId: string
  orderId: string
  operationId: string
  eventType: string
  ticketIds: string[]
  amountFen: number | null
  createdAt: string
}

export type OrderDetail = OrderSummary & {tickets: OrderTicket[]; history: OrderEvent[]}

function fail(label: string): ApiError {
  return new ApiError(`服务返回${label}格式不正确，请稍后重试`, 0, 'INVALID_RESPONSE', true)
}

function exact(raw: Record<string, unknown>, allowed: readonly string[], label: string): void {
  keys(raw, allowed, label)
  for (const key of allowed) {
    if (!(key in raw)) throw fail(`${label}字段 ${key} `)
  }
}

function dateText(value: unknown, label: string): string {
  const text = str(value, label)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text) || Number.isNaN(Date.parse(text))) throw fail(label)
  return text
}

function nDateText(value: unknown, label: string): string | null {
  if (value === null) return null
  return dateText(value, label)
}

function timestamp(value: unknown, label: string): string {
  const text = str(value, label)
  if (Number.isNaN(Date.parse(text))) throw fail(label)
  return text
}

const SUMMARY_KEYS = [
  'order_id', 'order_number', 'status', 'created_at', 'trip_id', 'title',
  'route_cities', 'departure_date', 'end_date', 'passenger_names', 'ticket_count',
  'total_amount_fen',
] as const

function parseSummaryFields(raw: Record<string, unknown>, _label: string): OrderSummary {
  return {
    orderId: str(raw.order_id, 'order_id'),
    orderNumber: str(raw.order_number, 'order_number'),
    status: oneOf(raw.status, ORDER_STATUSES, 'status'),
    createdAt: timestamp(raw.created_at, 'created_at'),
    tripId: nstr(raw.trip_id, 'trip_id'),
    title: str(raw.title, 'title'),
    routeCities: arr(raw.route_cities, 'route_cities').map(item => str(item, 'route_cities')),
    departureDate: nDateText(raw.departure_date, 'departure_date'),
    endDate: nDateText(raw.end_date, 'end_date'),
    passengerNames: arr(raw.passenger_names, 'passenger_names').map(item =>
      str(item, 'passenger_names'),
    ),
    ticketCount: int(raw.ticket_count, 'ticket_count', 0),
    totalAmountFen: int(raw.total_amount_fen, 'total_amount_fen', 0),
  }
}

export function parseOrderSummary(value: unknown): OrderSummary {
  const raw = obj(value, '订单摘要')
  exact(raw, SUMMARY_KEYS, '订单摘要')
  return parseSummaryFields(raw, '订单摘要')
}

function parseStation(value: unknown, label: string): OrderStation {
  const raw = obj(value, label)
  exact(raw, ['id', 'station_code', 'name', 'city'], label)
  return {
    id: str(raw.id, `${label}.id`),
    stationCode: str(raw.station_code, `${label}.station_code`),
    name: str(raw.name, `${label}.name`),
    city: str(raw.city, `${label}.city`),
  }
}

const TICKET_KEYS = [
  'ticket_id', 'order_id', 'passenger_id', 'passenger_name', 'passenger_position',
  'status', 'price_fen', 'issued_at', 'replaces_ticket_id', 'trip_id', 'trip_title',
  'segment_position', 'leg_position', 'candidate_id', 'train_number', 'train_type',
  'origin_station', 'destination_station', 'departure_at', 'arrival_at',
  'duration_minutes', 'seat_type', 'source', 'queried_at',
] as const

export function parseOrderTicket(value: unknown): OrderTicket {
  const raw = obj(value, '票据')
  exact(raw, TICKET_KEYS, '票据')
  const position = (key: 'segment_position' | 'leg_position', max: number) => {
    const parsed = int(raw[key], key, 1)
    if (parsed > max) throw fail(key)
    return parsed
  }
  const passengerPosition = int(raw.passenger_position, 'passenger_position', 1)
  if (passengerPosition > 5) throw fail('passenger_position')
  return {
    ticketId: str(raw.ticket_id, 'ticket_id'),
    orderId: str(raw.order_id, 'order_id'),
    passengerId: str(raw.passenger_id, 'passenger_id'),
    passengerName: str(raw.passenger_name, 'passenger_name'),
    passengerPosition,
    status: oneOf(raw.status, TICKET_STATUSES, 'status'),
    priceFen: int(raw.price_fen, 'price_fen', 0),
    issuedAt: timestamp(raw.issued_at, 'issued_at'),
    replacesTicketId: nstr(raw.replaces_ticket_id, 'replaces_ticket_id'),
    tripId: nstr(raw.trip_id, 'trip_id'),
    tripTitle: str(raw.trip_title, 'trip_title'),
    segmentPosition: position('segment_position', 4),
    legPosition: position('leg_position', 2),
    candidateId: str(raw.candidate_id, 'candidate_id'),
    trainNumber: str(raw.train_number, 'train_number'),
    trainType: oneOf(raw.train_type, TRAIN_TYPES, 'train_type'),
    originStation: parseStation(raw.origin_station, 'origin_station'),
    destinationStation: parseStation(raw.destination_station, 'destination_station'),
    departureAt: timestamp(raw.departure_at, 'departure_at'),
    arrivalAt: timestamp(raw.arrival_at, 'arrival_at'),
    durationMinutes: int(raw.duration_minutes, 'duration_minutes', 0),
    seatType: oneOf(raw.seat_type, SEAT_TYPES, 'seat_type'),
    source: oneOf(raw.source, SOURCES, 'source'),
    queriedAt: timestamp(raw.queried_at, 'queried_at'),
  }
}

const EVENT_KEYS = [
  'event_id', 'order_id', 'operation_id', 'event_type', 'ticket_ids', 'amount_fen',
  'created_at',
] as const

export function parseOrderEvent(value: unknown): OrderEvent {
  const raw = obj(value, '订单历史')
  exact(raw, EVENT_KEYS, '订单历史')
  return {
    eventId: str(raw.event_id, 'event_id'),
    orderId: str(raw.order_id, 'order_id'),
    operationId: str(raw.operation_id, 'operation_id'),
    eventType: str(raw.event_type, 'event_type'),
    ticketIds: arr(raw.ticket_ids, 'ticket_ids').map(item => str(item, 'ticket_ids')),
    amountFen: nint(raw.amount_fen, 'amount_fen', 0),
    createdAt: timestamp(raw.created_at, 'created_at'),
  }
}

const DETAIL_KEYS = [...SUMMARY_KEYS, 'tickets', 'history'] as const

export function parseOrderDetail(value: unknown): OrderDetail {
  const raw = obj(value, '订单详情')
  exact(raw, DETAIL_KEYS, '订单详情')
  const summary = parseSummaryFields(raw, '订单详情')
  const tickets = arr(raw.tickets, 'tickets').map(parseOrderTicket)
  const history = arr(raw.history, 'history').map(parseOrderEvent)
  const activeTickets = tickets.filter(ticket => ticket.status !== 'CHANGED')
  if (activeTickets.length !== summary.ticketCount) throw fail('票据数量')
  const byId = new Map(tickets.map(ticket => [ticket.ticketId, ticket]))
  const replacedOldIds = new Set<string>()
  for (const ticket of tickets) {
    if (ticket.orderId !== summary.orderId) throw fail('票据订单归属')
    if (ticket.replacesTicketId !== null) {
      const old = byId.get(ticket.replacesTicketId)
      if (!old || old.status !== 'CHANGED' || replacedOldIds.has(old.ticketId)) {
        throw fail('票据替换关系')
      }
      if (old.passengerId !== ticket.passengerId || old.orderId !== ticket.orderId) {
        throw fail('票据替换关系')
      }
      replacedOldIds.add(old.ticketId)
    }
  }
  return {...summary, tickets, history}
}

export function parseOrderList(value: unknown): OrderSummary[] {
  const raw = obj(value, '订单列表')
  exact(raw, ['items'], '订单列表')
  return arr(raw.items, 'items').map(parseOrderSummary)
}

export function parseOrderEvents(value: unknown): OrderEvent[] {
  const raw = obj(value, '订单历史')
  exact(raw, ['items'], '订单历史')
  return arr(raw.items, 'items').map(parseOrderEvent)
}

export async function listOrders(
  filters: {query?: string; status?: OrderStatus; departureDate?: string; tripId?: string} = {},
  fetchImpl?: FetchLike,
): Promise<OrderSummary[]> {
  const params = new URLSearchParams()
  const query = filters.query?.trim()
  if (query) params.set('q', query)
  if (filters.status) params.set('status', filters.status)
  if (filters.departureDate) params.set('departure_date', filters.departureDate)
  if (filters.tripId) params.set('trip_id', filters.tripId)
  const suffix = params.toString() ? `?${params.toString()}` : ''
  const data = await requestApi<unknown>(`/orders${suffix}`, {}, fetchImpl)
  return parseOrderList(data)
}

export async function getOrderDetail(
  orderId: string,
  fetchImpl?: FetchLike,
): Promise<OrderDetail> {
  const data = await requestApi<unknown>(
    `/orders/${encodeURIComponent(orderId)}`,
    {},
    fetchImpl,
  )
  return parseOrderDetail(data)
}

export async function listOrderEvents(
  orderId: string,
  fetchImpl?: FetchLike,
): Promise<OrderEvent[]> {
  const data = await requestApi<unknown>(
    `/orders/${encodeURIComponent(orderId)}/events`,
    {},
    fetchImpl,
  )
  return parseOrderEvents(data)
}

export function orderErrorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}
