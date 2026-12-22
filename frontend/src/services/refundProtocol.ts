// 退票协议严格解析：只读试算响应与会话待确认退票报价（拒绝未知/缺失/损坏字段）。
import {arr, bool, int, keys, nint, nstr, obj, oneOf, str} from './canvasJson'
import {ApiError} from './conversations'

export const REFUND_CONFIRM_TEXT = '确认退票'

export function sameTicketBatch(targets: string[], expected: string[]): boolean {
  if (targets.length !== expected.length) return false
  const set = new Set(targets)
  return set.size === targets.length && expected.every(item => set.has(item))
}
const ORDER_STATUSES = ['ISSUED', 'PARTIALLY_REFUNDED', 'REFUNDED', 'COMPLETED'] as const
const SEAT_TYPES = [
  'BUSINESS_CLASS', 'FIRST_CLASS', 'SECOND_CLASS', 'SOFT_SLEEPER',
  'HARD_SLEEPER', 'HARD_SEAT', 'NO_SEAT',
] as const
const SOURCES = ['LOCAL_SIMULATED', 'ONLINE_JISU'] as const
const PENDING_STATUSES = [
  'PENDING', 'PAUSED', 'CANCELLED', 'EXPIRED', 'CONFIRMED', 'SUCCEEDED', 'FAILED', 'INVALIDATED',
] as const

export type RefundFeeItem = {
  ticketId: string
  feeFen: number | null
  ruleVersion: string | null
  passengerName: string | null
  passengerPosition: number | null
  segmentPosition: number | null
  legPosition: number | null
  trainNumber: string | null
  originStationName: string | null
  destinationStationName: string | null
  departureAt: string | null
  seatType: string | null
  source: string | null
  priceFen: number | null
  refundAmountFen: number | null
  reasonCode: string | null
  message: string | null
}

export type RefundSegment = {
  segmentPosition: number
  legPositions: number[]
  ticketIds: string[]
  passengerNames: string[]
  ticketCount: number
  totalPriceFen: number | null
  totalFeeFen: number | null
  totalRefundFen: number | null
  summary: string
}

export type RefundRestoration = {
  serviceId: string
  candidateId: string
  seatType: string
  segmentPosition: number
  legPosition: number
  restoreCount: number
}

export type RefundImpact = {
  ticketIds: string[]
  ticketCount: number
  passengerCount: number
  segmentPositions: number[]
  orderStatusBefore: string
  orderStatusAfter: string
  localInventoryRestorations: RefundRestoration[]
  onlineSnapshotOnly: boolean
  modifiesOnlineInventory: boolean
  realPayment: boolean
  summary: string
}

export type RefundEstimate = {
  orderId: string
  action: 'REFUND'
  items: RefundFeeItem[]
  totalFeeFen: number | null
  totalRefundFen: number | null
  feeRuleVersion: string | null
  feeRuleSource: string | null
  segments: RefundSegment[]
  impact: RefundImpact | null
  reasonCode: string | null
  message: string | null
}

export type PendingRefund = {
  conversationId: string
  operationId: string
  status: string
  targets: string[]
  confirmed: boolean
  expiresAt: string | null
  orderId: string | null
  orderNumber: string | null
  feeFen: number | null
  totalAmountFen: number | null
  ticketCount: number | null
  passengerCount: number | null
  ruleVersion: string | null
  ruleSource: string | null
  impactSummary: string | null
  sources: string[]
  segmentPositions: number[]
}

export type RefundRunResult = {
  conversationId: string
  runStatus: string
  pending: PendingRefund | null
  reply: string
}

function fail(label: string): ApiError {
  return new ApiError(`服务返回${label}格式不正确，请稍后重试`, 0, 'INVALID_RESPONSE', true)
}

function exact(raw: Record<string, unknown>, allowed: readonly string[], label: string): void {
  keys(raw, allowed, label)
  for (const key of allowed) {
    if (!(key in raw)) throw fail(`${label}字段 ${key} `)
  }
}

function timestamp(value: unknown, label: string): string {
  const text = str(value, label)
  if (Number.isNaN(Date.parse(text))) throw fail(label)
  return text
}

function nTimestamp(value: unknown, label: string): string | null {
  if (value === null) return null
  return timestamp(value, label)
}

const ITEM_KEYS = [
  'ticket_id', 'fee_fen', 'rule_version', 'passenger_name', 'passenger_position',
  'segment_position', 'leg_position', 'train_number', 'origin_station_name',
  'destination_station_name', 'departure_at', 'seat_type', 'source', 'price_fen',
  'refund_amount_fen', 'reason_code', 'message',
] as const
const CHANGE_OPTIONAL_ITEM_KEYS = [
  'new_price_fen', 'price_difference_fen', 'settlement_fen', 'new_candidate_id',
  'new_train_number', 'new_train_type', 'new_origin_station_name',
  'new_destination_station_name', 'new_departure_at', 'new_arrival_at',
  'new_seat_type', 'new_source', 'change_fee_fen', 'difference_refund_fee_fen',
] as const

function parseItem(value: unknown): RefundFeeItem {
  const raw = obj(value, '退票试算明细')
  keys(raw, [...ITEM_KEYS, ...CHANGE_OPTIONAL_ITEM_KEYS], '退票试算明细')
  for (const key of ITEM_KEYS) {
    if (!(key in raw)) throw fail(`退票试算明细字段 ${key} `)
  }
  for (const key of ['change_fee_fen', 'difference_refund_fee_fen'] as const) {
    if (key in raw) nint(raw[key], key, 0)
  }
  const nOptionalInt = (key: string, min: number, max = Infinity) => {
    const parsed = nint(raw[key], key, min)
    if (parsed !== null && parsed > max) throw fail(key)
    return parsed
  }
  return {
    ticketId: str(raw.ticket_id, 'ticket_id'),
    feeFen: nint(raw.fee_fen, 'fee_fen', 0),
    ruleVersion: nstr(raw.rule_version, 'rule_version'),
    passengerName: nstr(raw.passenger_name, 'passenger_name'),
    passengerPosition: nOptionalInt('passenger_position', 1, 5),
    segmentPosition: nOptionalInt('segment_position', 1, 4),
    legPosition: nOptionalInt('leg_position', 1, 2),
    trainNumber: nstr(raw.train_number, 'train_number'),
    originStationName: nstr(raw.origin_station_name, 'origin_station_name'),
    destinationStationName: nstr(raw.destination_station_name, 'destination_station_name'),
    departureAt: nTimestamp(raw.departure_at, 'departure_at'),
    seatType: raw.seat_type === null ? null : oneOf(raw.seat_type, SEAT_TYPES, 'seat_type'),
    source: raw.source === null ? null : oneOf(raw.source, SOURCES, 'source'),
    priceFen: nint(raw.price_fen, 'price_fen', 0),
    refundAmountFen: nint(raw.refund_amount_fen, 'refund_amount_fen', 0),
    reasonCode: nstr(raw.reason_code, 'reason_code'),
    message: nstr(raw.message, 'message'),
  }
}

const SEGMENT_KEYS = [
  'segment_position', 'leg_positions', 'ticket_ids', 'passenger_names', 'ticket_count',
  'total_price_fen', 'total_fee_fen', 'total_refund_fen', 'summary',
] as const

function parseSegment(value: unknown): RefundSegment {
  const raw = obj(value, '退票分段')
  exact(raw, SEGMENT_KEYS, '退票分段')
  const segmentPosition = int(raw.segment_position, 'segment_position', 1)
  if (segmentPosition > 4) throw fail('segment_position')
  return {
    segmentPosition,
    legPositions: arr(raw.leg_positions, 'leg_positions').map(item => int(item, 'leg_positions', 1)),
    ticketIds: arr(raw.ticket_ids, 'ticket_ids').map(item => str(item, 'ticket_ids')),
    passengerNames: arr(raw.passenger_names, 'passenger_names').map(item =>
      str(item, 'passenger_names'),
    ),
    ticketCount: int(raw.ticket_count, 'ticket_count', 1),
    totalPriceFen: nint(raw.total_price_fen, 'total_price_fen', 0),
    totalFeeFen: nint(raw.total_fee_fen, 'total_fee_fen', 0),
    totalRefundFen: nint(raw.total_refund_fen, 'total_refund_fen', 0),
    summary: str(raw.summary, 'summary'),
  }
}

const RESTORATION_KEYS = [
  'service_id', 'candidate_id', 'seat_type', 'segment_position', 'leg_position', 'restore_count',
] as const

function parseRestoration(value: unknown): RefundRestoration {
  const raw = obj(value, '退票库存返还')
  exact(raw, RESTORATION_KEYS, '退票库存返还')
  return {
    serviceId: str(raw.service_id, 'service_id'),
    candidateId: str(raw.candidate_id, 'candidate_id'),
    seatType: oneOf(raw.seat_type, SEAT_TYPES, 'seat_type'),
    segmentPosition: int(raw.segment_position, 'segment_position', 1),
    legPosition: int(raw.leg_position, 'leg_position', 1),
    restoreCount: int(raw.restore_count, 'restore_count', 1),
  }
}

const IMPACT_KEYS = [
  'ticket_ids', 'ticket_count', 'passenger_count', 'segment_positions',
  'order_status_before', 'order_status_after', 'local_inventory_restorations',
  'online_snapshot_only', 'modifies_online_inventory', 'real_payment', 'summary',
] as const

function parseImpact(value: unknown): RefundImpact {
  const raw = obj(value, '退票影响')
  exact(raw, IMPACT_KEYS, '退票影响')
  return {
    ticketIds: arr(raw.ticket_ids, 'ticket_ids').map(item => str(item, 'ticket_ids')),
    ticketCount: int(raw.ticket_count, 'ticket_count', 1),
    passengerCount: int(raw.passenger_count, 'passenger_count', 1),
    segmentPositions: arr(raw.segment_positions, 'segment_positions').map(item =>
      int(item, 'segment_positions', 1),
    ),
    orderStatusBefore: oneOf(raw.order_status_before, ORDER_STATUSES, 'order_status_before'),
    orderStatusAfter: oneOf(raw.order_status_after, ORDER_STATUSES, 'order_status_after'),
    localInventoryRestorations: arr(
      raw.local_inventory_restorations,
      'local_inventory_restorations',
    ).map(parseRestoration),
    onlineSnapshotOnly: bool(raw.online_snapshot_only, 'online_snapshot_only'),
    modifiesOnlineInventory: bool(raw.modifies_online_inventory, 'modifies_online_inventory'),
    realPayment: bool(raw.real_payment, 'real_payment'),
    summary: str(raw.summary, 'summary'),
  }
}

const ESTIMATE_KEYS = [
  'order_id', 'action', 'items', 'total_fee_fen', 'total_refund_fen',
  'fee_rule_version', 'fee_rule_source', 'segments', 'impact', 'reason_code', 'message',
] as const
const CHANGE_OPTIONAL_ESTIMATE_KEYS = [
  'total_price_difference_fen', 'total_settlement_fen', 'settlement_direction',
  'change_segments', 'change_impact',
  'total_change_fee_fen', 'total_difference_refund_fee_fen',
  'difference_fee_rule_version', 'difference_fee_rule_source',
] as const

export function parseRefundEstimate(value: unknown): RefundEstimate {
  const raw = obj(value, '退票试算')
  keys(raw, [...ESTIMATE_KEYS, ...CHANGE_OPTIONAL_ESTIMATE_KEYS], '退票试算')
  for (const key of ESTIMATE_KEYS) {
    if (!(key in raw)) throw fail(`退票试算字段 ${key} `)
  }
  for (const key of ['total_change_fee_fen', 'total_difference_refund_fee_fen'] as const) {
    if (key in raw) nint(raw[key], key, 0)
  }
  for (const key of ['difference_fee_rule_version', 'difference_fee_rule_source'] as const) {
    if (key in raw) nstr(raw[key], key)
  }
  const action = oneOf(raw.action, ['REFUND'] as const, 'action')
  return {
    orderId: str(raw.order_id, 'order_id'),
    action,
    items: arr(raw.items, 'items').map(parseItem),
    totalFeeFen: nint(raw.total_fee_fen, 'total_fee_fen', 0),
    totalRefundFen: nint(raw.total_refund_fen, 'total_refund_fen', 0),
    feeRuleVersion: nstr(raw.fee_rule_version, 'fee_rule_version'),
    feeRuleSource: nstr(raw.fee_rule_source, 'fee_rule_source'),
    segments: arr(raw.segments, 'segments').map(parseSegment),
    impact: raw.impact === null ? null : parseImpact(raw.impact),
    reasonCode: nstr(raw.reason_code, 'reason_code'),
    message: nstr(raw.message, 'message'),
  }
}

const PENDING_KEYS = [
  'operation_id', 'operation_type', 'status', 'targets', 'quote', 'expected_revision',
  'expires_at', 'confirmed',
] as const
const PENDING_QUOTE_REQUIRED_KEYS = [
  'quote_type', 'fee_fen', 'total_amount_fen', 'difference_fen', 'status', 'order_id',
  'order_number', 'fee_rule_version', 'fee_rule_source', 'ticket_count', 'passenger_count',
  'sources', 'segment_positions', 'impact_summary',
] as const
const PENDING_QUOTE_KEYS = [
  ...PENDING_QUOTE_REQUIRED_KEYS, 'plan_id', 'revision', 'option_id',
] as const

function parsePendingOperation(value: unknown, conversationId: string): PendingRefund | null {
  const raw = obj(value, '待确认操作')
  exact(raw, PENDING_KEYS, '待确认操作')
  const operationType = str(raw.operation_type, 'operation_type')
  if (operationType !== 'REFUND') return null
  const quote = obj(raw.quote, '待确认退票报价')
  keys(quote, PENDING_QUOTE_KEYS, '待确认退票报价')
  for (const key of PENDING_QUOTE_REQUIRED_KEYS) {
    if (!(key in quote)) throw fail(`待确认退票报价字段 ${key} `)
  }
  if (oneOf(quote.quote_type, ['REFUND'] as const, 'quote_type') !== 'REFUND') return null
  if ('plan_id' in quote) nstr(quote.plan_id, 'plan_id')
  if ('option_id' in quote) nstr(quote.option_id, 'option_id')
  if ('revision' in quote) nint(quote.revision, 'revision', 1)
  const status = oneOf(raw.status, PENDING_STATUSES, 'status')
  return {
    conversationId,
    operationId: str(raw.operation_id, 'operation_id'),
    status,
    targets: arr(raw.targets, 'targets').map(item => str(item, 'targets')),
    confirmed: bool(raw.confirmed, 'confirmed'),
    expiresAt: nstr(raw.expires_at, 'expires_at'),
    orderId: nstr(quote.order_id, 'order_id'),
    orderNumber: nstr(quote.order_number, 'order_number'),
    feeFen: nint(quote.fee_fen, 'fee_fen', 0),
    totalAmountFen: nint(quote.total_amount_fen, 'total_amount_fen', 0),
    ticketCount: nint(quote.ticket_count, 'ticket_count', 0),
    passengerCount: nint(quote.passenger_count, 'passenger_count', 0),
    ruleVersion: nstr(quote.fee_rule_version, 'fee_rule_version'),
    ruleSource: nstr(quote.fee_rule_source, 'fee_rule_source'),
    impactSummary: nstr(quote.impact_summary, 'impact_summary'),
    sources: arr(quote.sources, 'sources').map(item => oneOf(item, SOURCES, 'sources')),
    segmentPositions: arr(quote.segment_positions, 'segment_positions').map(item =>
      int(item, 'segment_positions', 1),
    ),
  }
}

export function parseConversationPendingRefund(
  value: unknown,
  conversationId: string,
): PendingRefund | null {
  const raw = obj(value, '会话详情')
  const state = obj(raw.state, '会话状态')
  const focus = obj(state.focus, '会话焦点')
  const working = focus.working_memory
  if (working === undefined || working === null) return null
  const workingObject = obj(working, '工作记忆')
  const pending = workingObject.pending_operation
  if (pending === undefined || pending === null) return null
  return parsePendingOperation(pending, conversationId)
}
