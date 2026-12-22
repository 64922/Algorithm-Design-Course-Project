// 改签协议严格解析：只读试算响应、候选车次与会话待确认改签报价。
// 暂不与已验收退票流程（refundProtocol.ts/refunds.ts）共用解析层：改签含逐票替代、
// 差额退票费与结算方向等独立演进字段，保持独立可避免改动回归既有退票入口。
import {arr, bool, int, keys, nint, nstr, obj, oneOf, str} from './canvasJson'
import {ApiError} from './conversations'
import type {PendingChange} from './changePendingProtocol'

export {parseConversationPendingChange} from './changePendingProtocol'
export type {PendingChange} from './changePendingProtocol'

export const CHANGE_CONFIRM_TEXT = '确认改签'
const ORDER_STATUSES = ['ISSUED', 'PARTIALLY_REFUNDED', 'REFUNDED', 'COMPLETED'] as const
const SETTLEMENT_DIRECTIONS = ['PAY', 'REFUND', 'EVEN'] as const
const TRAIN_TYPES = ['G', 'D', 'C', 'Z', 'T', 'K', 'OTHER'] as const
const SEAT_TYPES = [
  'BUSINESS_CLASS', 'FIRST_CLASS', 'SECOND_CLASS', 'SOFT_SLEEPER',
  'HARD_SLEEPER', 'HARD_SEAT', 'NO_SEAT',
] as const
const SOURCES = ['LOCAL_SIMULATED', 'ONLINE_JISU'] as const

export type ChangeStation = {id: string; stationCode: string; name: string; city: string}

export type ChangeCandidate = {
  candidateId: string
  trainNumber: string
  trainType: string
  originStation: ChangeStation
  destinationStation: ChangeStation
  departureAt: string
  arrivalAt: string
  durationMinutes: number
  seatType: string
  priceFen: number
  remaining: number
  source: string
  queriedAt: string
}

export type ChangeCandidateList = {
  orderId: string
  ticketId: string
  items: ChangeCandidate[]
}

export type ChangeFeeItem = {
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
  newPriceFen: number | null
  changeFeeFen: number | null
  differenceRefundFeeFen: number | null
  priceDifferenceFen: number | null
  settlementFen: number | null
  newCandidateId: string | null
  newTrainNumber: string | null
  newTrainType: string | null
  newOriginStationName: string | null
  newDestinationStationName: string | null
  newDepartureAt: string | null
  newArrivalAt: string | null
  newSeatType: string | null
  newSource: string | null
  reasonCode: string | null
  message: string | null
}

export type ChangeSegment = {
  segmentPosition: number
  legPositions: number[]
  ticketIds: string[]
  passengerNames: string[]
  ticketCount: number
  totalOldPriceFen: number | null
  totalNewPriceFen: number | null
  totalFeeFen: number | null
  totalPriceDifferenceFen: number | null
  totalSettlementFen: number | null
  summary: string
}

export type ChangeRestoration = {
  serviceId: string
  candidateId: string
  seatType: string
  segmentPosition: number
  legPosition: number
  restoreCount: number
}

export type ChangeDeduction = {
  serviceId: string
  candidateId: string
  seatType: string
  segmentPosition: number
  legPosition: number
  passengerCount: number
}

export type ChangeImpact = {
  ticketIds: string[]
  ticketCount: number
  passengerCount: number
  segmentPositions: number[]
  orderStatusBefore: string
  orderStatusAfter: string
  localInventoryRestorations: ChangeRestoration[]
  localInventoryDeductions: ChangeDeduction[]
  onlineSnapshotOnly: boolean
  modifiesOnlineInventory: boolean
  realPayment: boolean
  summary: string
}

export type ChangeEstimate = {
  orderId: string
  action: 'CHANGE'
  items: ChangeFeeItem[]
  totalFeeFen: number | null
  totalChangeFeeFen: number | null
  totalDifferenceRefundFeeFen: number | null
  totalPriceDifferenceFen: number | null
  totalSettlementFen: number | null
  settlementDirection: 'PAY' | 'REFUND' | 'EVEN' | null
  feeRuleVersion: string | null
  feeRuleSource: string | null
  differenceFeeRuleVersion: string | null
  differenceFeeRuleSource: string | null
  changeSegments: ChangeSegment[]
  changeImpact: ChangeImpact | null
  reasonCode: string | null
  message: string | null
}

export type ChangeRunResult = {
  conversationId: string
  runStatus: string
  pending: PendingChange | null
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

function parseStation(value: unknown, label: string): ChangeStation {
  const raw = obj(value, label)
  exact(raw, ['id', 'station_code', 'name', 'city'], label)
  return {
    id: str(raw.id, `${label}.id`),
    stationCode: str(raw.station_code, `${label}.station_code`),
    name: str(raw.name, `${label}.name`),
    city: str(raw.city, `${label}.city`),
  }
}

export function parseChangeCandidateList(value: unknown): ChangeCandidateList {
  const raw = obj(value, '改签候选车次')
  exact(raw, ['order_id', 'ticket_id', 'items'], '改签候选车次')
  return {
    orderId: str(raw.order_id, 'order_id'),
    ticketId: str(raw.ticket_id, 'ticket_id'),
    items: arr(raw.items, 'items').map(item => {
      const row = obj(item, '改签候选车次项')
      exact(row, [
        'candidate_id', 'train_number', 'train_type', 'origin_station',
        'destination_station', 'departure_at', 'arrival_at', 'duration_minutes',
        'seat_type', 'price_fen', 'remaining', 'source', 'queried_at',
      ], '改签候选车次项')
      return {
        candidateId: str(row.candidate_id, 'candidate_id'),
        trainNumber: str(row.train_number, 'train_number'),
        trainType: oneOf(row.train_type, TRAIN_TYPES, 'train_type'),
        originStation: parseStation(row.origin_station, 'origin_station'),
        destinationStation: parseStation(row.destination_station, 'destination_station'),
        departureAt: timestamp(row.departure_at, 'departure_at'),
        arrivalAt: timestamp(row.arrival_at, 'arrival_at'),
        durationMinutes: int(row.duration_minutes, 'duration_minutes', 0),
        seatType: oneOf(row.seat_type, SEAT_TYPES, 'seat_type'),
        priceFen: int(row.price_fen, 'price_fen', 0),
        remaining: int(row.remaining, 'remaining', 0),
        source: oneOf(row.source, SOURCES, 'source'),
        queriedAt: timestamp(row.queried_at, 'queried_at'),
      }
    }),
  }
}

const ITEM_KEYS = [
  'ticket_id', 'fee_fen', 'rule_version', 'passenger_name', 'passenger_position',
  'segment_position', 'leg_position', 'train_number', 'origin_station_name',
  'destination_station_name', 'departure_at', 'seat_type', 'source', 'price_fen',
  'refund_amount_fen', 'reason_code', 'message', 'new_price_fen',
  'change_fee_fen', 'difference_refund_fee_fen',
  'price_difference_fen', 'settlement_fen', 'new_candidate_id', 'new_train_number',
  'new_train_type', 'new_origin_station_name', 'new_destination_station_name',
  'new_departure_at', 'new_arrival_at', 'new_seat_type', 'new_source',
] as const

function parseItem(value: unknown): ChangeFeeItem {
  const raw = obj(value, '改签试算明细')
  exact(raw, ITEM_KEYS, '改签试算明细')
  const optionalEnum = <T extends string>(
    key: string,
    values: readonly T[],
    label: string,
  ): T | null => raw[key] === null ? null : oneOf(raw[key], values, label)
  const optionalInt = (key: string, min = -Infinity, max = Infinity): number | null => {
    const parsed = nint(raw[key], key, min)
    if (parsed !== null && parsed > max) throw fail(key)
    return parsed
  }
  const feeFen = nint(raw.fee_fen, 'fee_fen', 0)
  const changeFeeFen = nint(raw.change_fee_fen, 'change_fee_fen', 0)
  const differenceRefundFeeFen = nint(
    raw.difference_refund_fee_fen, 'difference_refund_fee_fen', 0,
  )
  if (feeFen !== null) {
    if (changeFeeFen === null || differenceRefundFeeFen === null) {
      throw fail('改签手续费构成')
    }
    if (feeFen !== changeFeeFen + differenceRefundFeeFen) {
      throw fail('fee_fen')
    }
  } else if (changeFeeFen !== null || differenceRefundFeeFen !== null) {
    throw fail('change_fee_fen')
  }
  return {
    ticketId: str(raw.ticket_id, 'ticket_id'),
    feeFen,
    ruleVersion: nstr(raw.rule_version, 'rule_version'),
    passengerName: nstr(raw.passenger_name, 'passenger_name'),
    passengerPosition: optionalInt('passenger_position', 1, 5),
    segmentPosition: optionalInt('segment_position', 1, 4),
    legPosition: optionalInt('leg_position', 1, 2),
    trainNumber: nstr(raw.train_number, 'train_number'),
    originStationName: nstr(raw.origin_station_name, 'origin_station_name'),
    destinationStationName: nstr(raw.destination_station_name, 'destination_station_name'),
    departureAt: nTimestamp(raw.departure_at, 'departure_at'),
    seatType: optionalEnum('seat_type', SEAT_TYPES, 'seat_type'),
    source: optionalEnum('source', SOURCES, 'source'),
    priceFen: nint(raw.price_fen, 'price_fen', 0),
    newPriceFen: nint(raw.new_price_fen, 'new_price_fen', 0),
    changeFeeFen,
    differenceRefundFeeFen,
    priceDifferenceFen: nint(raw.price_difference_fen, 'price_difference_fen'),
    settlementFen: nint(raw.settlement_fen, 'settlement_fen'),
    newCandidateId: nstr(raw.new_candidate_id, 'new_candidate_id'),
    newTrainNumber: nstr(raw.new_train_number, 'new_train_number'),
    newTrainType: optionalEnum('new_train_type', TRAIN_TYPES, 'new_train_type'),
    newOriginStationName: nstr(raw.new_origin_station_name, 'new_origin_station_name'),
    newDestinationStationName: nstr(
      raw.new_destination_station_name, 'new_destination_station_name',
    ),
    newDepartureAt: nTimestamp(raw.new_departure_at, 'new_departure_at'),
    newArrivalAt: nTimestamp(raw.new_arrival_at, 'new_arrival_at'),
    newSeatType: optionalEnum('new_seat_type', SEAT_TYPES, 'new_seat_type'),
    newSource: optionalEnum('new_source', SOURCES, 'new_source'),
    reasonCode: nstr(raw.reason_code, 'reason_code'),
    message: nstr(raw.message, 'message'),
  }
}

const SEGMENT_KEYS = [
  'segment_position', 'leg_positions', 'ticket_ids', 'passenger_names', 'ticket_count',
  'total_old_price_fen', 'total_new_price_fen', 'total_fee_fen',
  'total_price_difference_fen', 'total_settlement_fen', 'summary',
] as const

function parseSegment(value: unknown): ChangeSegment {
  const raw = obj(value, '改签分段')
  exact(raw, SEGMENT_KEYS, '改签分段')
  const segmentPosition = int(raw.segment_position, 'segment_position', 1)
  if (segmentPosition > 4) throw fail('segment_position')
  return {
    segmentPosition,
    legPositions: arr(raw.leg_positions, 'leg_positions').map(item =>
      int(item, 'leg_positions', 1),
    ),
    ticketIds: arr(raw.ticket_ids, 'ticket_ids').map(item => str(item, 'ticket_ids')),
    passengerNames: arr(raw.passenger_names, 'passenger_names').map(item =>
      str(item, 'passenger_names'),
    ),
    ticketCount: int(raw.ticket_count, 'ticket_count', 1),
    totalOldPriceFen: nint(raw.total_old_price_fen, 'total_old_price_fen', 0),
    totalNewPriceFen: nint(raw.total_new_price_fen, 'total_new_price_fen', 0),
    totalFeeFen: nint(raw.total_fee_fen, 'total_fee_fen', 0),
    totalPriceDifferenceFen: nint(raw.total_price_difference_fen, 'total_price_difference_fen'),
    totalSettlementFen: nint(raw.total_settlement_fen, 'total_settlement_fen'),
    summary: str(raw.summary, 'summary'),
  }
}

const RESTORATION_KEYS = [
  'service_id', 'candidate_id', 'seat_type', 'segment_position', 'leg_position', 'restore_count',
] as const

function parseRestoration(value: unknown): ChangeRestoration {
  const raw = obj(value, '改签库存返还')
  exact(raw, RESTORATION_KEYS, '改签库存返还')
  return {
    serviceId: str(raw.service_id, 'service_id'),
    candidateId: str(raw.candidate_id, 'candidate_id'),
    seatType: oneOf(raw.seat_type, SEAT_TYPES, 'seat_type'),
    segmentPosition: int(raw.segment_position, 'segment_position', 1),
    legPosition: int(raw.leg_position, 'leg_position', 1),
    restoreCount: int(raw.restore_count, 'restore_count', 1),
  }
}

const DEDUCTION_KEYS = [
  'service_id', 'candidate_id', 'seat_type', 'segment_position', 'leg_position',
  'passenger_count',
] as const

function parseDeduction(value: unknown): ChangeDeduction {
  const raw = obj(value, '改签库存扣减')
  exact(raw, DEDUCTION_KEYS, '改签库存扣减')
  return {
    serviceId: str(raw.service_id, 'service_id'),
    candidateId: str(raw.candidate_id, 'candidate_id'),
    seatType: oneOf(raw.seat_type, SEAT_TYPES, 'seat_type'),
    segmentPosition: int(raw.segment_position, 'segment_position', 1),
    legPosition: int(raw.leg_position, 'leg_position', 1),
    passengerCount: int(raw.passenger_count, 'passenger_count', 1),
  }
}

const IMPACT_KEYS = [
  'ticket_ids', 'ticket_count', 'passenger_count', 'segment_positions',
  'order_status_before', 'order_status_after', 'local_inventory_restorations',
  'local_inventory_deductions', 'online_snapshot_only', 'modifies_online_inventory',
  'real_payment', 'summary',
] as const

function parseImpact(value: unknown): ChangeImpact {
  const raw = obj(value, '改签影响')
  exact(raw, IMPACT_KEYS, '改签影响')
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
      raw.local_inventory_restorations, 'local_inventory_restorations',
    ).map(parseRestoration),
    localInventoryDeductions: arr(
      raw.local_inventory_deductions, 'local_inventory_deductions',
    ).map(parseDeduction),
    onlineSnapshotOnly: bool(raw.online_snapshot_only, 'online_snapshot_only'),
    modifiesOnlineInventory: bool(raw.modifies_online_inventory, 'modifies_online_inventory'),
    realPayment: bool(raw.real_payment, 'real_payment'),
    summary: str(raw.summary, 'summary'),
  }
}

const ESTIMATE_KEYS = [
  'order_id', 'action', 'items', 'total_fee_fen', 'total_refund_fen',
  'fee_rule_version', 'fee_rule_source', 'segments', 'impact', 'reason_code', 'message',
  'total_price_difference_fen', 'total_settlement_fen', 'settlement_direction',
  'change_segments', 'change_impact',
  'total_change_fee_fen', 'total_difference_refund_fee_fen',
  'difference_fee_rule_version', 'difference_fee_rule_source',
] as const

export function parseChangeEstimate(value: unknown): ChangeEstimate {
  const raw = obj(value, '改签试算')
  exact(raw, ESTIMATE_KEYS, '改签试算')
  const action = oneOf(raw.action, ['CHANGE'] as const, 'action')
  if (!Array.isArray(raw.change_segments)) throw fail('change_segments')
  if (raw.change_impact !== null && typeof raw.change_impact !== 'object') {
    throw fail('change_impact')
  }
  if (raw.impact !== null) throw fail('impact')
  if (arr(raw.segments, 'segments').length !== 0) throw fail('segments')
  const totalFeeFen = nint(raw.total_fee_fen, 'total_fee_fen', 0)
  const totalChangeFeeFen = nint(raw.total_change_fee_fen, 'total_change_fee_fen', 0)
  const totalDifferenceRefundFeeFen = nint(
    raw.total_difference_refund_fee_fen, 'total_difference_refund_fee_fen', 0,
  )
  if (totalFeeFen !== null) {
    if (totalChangeFeeFen === null || totalDifferenceRefundFeeFen === null) {
      throw fail('改签手续费构成合计')
    }
    if (totalFeeFen !== totalChangeFeeFen + totalDifferenceRefundFeeFen) {
      throw fail('total_fee_fen')
    }
  } else if (totalChangeFeeFen !== null || totalDifferenceRefundFeeFen !== null) {
    throw fail('total_change_fee_fen')
  }
  return {
    orderId: str(raw.order_id, 'order_id'),
    action,
    items: arr(raw.items, 'items').map(parseItem),
    totalFeeFen,
    totalChangeFeeFen,
    totalDifferenceRefundFeeFen,
    totalPriceDifferenceFen: nint(raw.total_price_difference_fen, 'total_price_difference_fen'),
    totalSettlementFen: nint(raw.total_settlement_fen, 'total_settlement_fen'),
    settlementDirection: raw.settlement_direction === null
      ? null
      : oneOf(raw.settlement_direction, SETTLEMENT_DIRECTIONS, 'settlement_direction'),
    feeRuleVersion: nstr(raw.fee_rule_version, 'fee_rule_version'),
    feeRuleSource: nstr(raw.fee_rule_source, 'fee_rule_source'),
    differenceFeeRuleVersion: nstr(
      raw.difference_fee_rule_version, 'difference_fee_rule_version',
    ),
    differenceFeeRuleSource: nstr(
      raw.difference_fee_rule_source, 'difference_fee_rule_source',
    ),
    changeSegments: arr(raw.change_segments, 'change_segments').map(parseSegment),
    changeImpact: raw.change_impact === null ? null : parseImpact(raw.change_impact),
    reasonCode: nstr(raw.reason_code, 'reason_code'),
    message: nstr(raw.message, 'message'),
  }
}
