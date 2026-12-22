// 待确认改签报价摘要严格解析：独立于退票摘要解析，避免改动回归既有退票入口。
import {arr, bool, int, keys, nint, nstr, obj, oneOf, str} from './canvasJson'
import {ApiError} from './conversations'

const SOURCES = ['LOCAL_SIMULATED', 'ONLINE_JISU'] as const
const PENDING_STATUSES = [
  'PENDING', 'PAUSED', 'CANCELLED', 'EXPIRED', 'CONFIRMED', 'SUCCEEDED', 'FAILED', 'INVALIDATED',
] as const

export type PendingChange = {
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
  differenceFen: number | null
  changeFeeFen: number | null
  differenceRefundFeeFen: number | null
  ticketCount: number | null
  passengerCount: number | null
  ruleVersion: string | null
  ruleSource: string | null
  differenceFeeRuleVersion: string | null
  differenceFeeRuleSource: string | null
  impactSummary: string | null
  sources: string[]
  segmentPositions: number[]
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
  'change_fee_fen', 'difference_refund_fee_fen',
  'difference_fee_rule_version', 'difference_fee_rule_source',
] as const

function parsePendingOperation(value: unknown, conversationId: string): PendingChange | null {
  const raw = obj(value, '待确认操作')
  exact(raw, PENDING_KEYS, '待确认操作')
  const operationType = str(raw.operation_type, 'operation_type')
  if (operationType !== 'CHANGE') return null
  const quote = obj(raw.quote, '待确认改签报价')
  keys(quote, PENDING_QUOTE_KEYS, '待确认改签报价')
  for (const key of PENDING_QUOTE_REQUIRED_KEYS) {
    if (!(key in quote)) throw fail(`待确认改签报价字段 ${key} `)
  }
  if (oneOf(quote.quote_type, ['CHANGE'] as const, 'quote_type') !== 'CHANGE') return null
  if ('plan_id' in quote) nstr(quote.plan_id, 'plan_id')
  if ('option_id' in quote) nstr(quote.option_id, 'option_id')
  if ('revision' in quote) nint(quote.revision, 'revision', 1)
  if ('change_fee_fen' in quote) nint(quote.change_fee_fen, 'change_fee_fen', 0)
  if ('difference_refund_fee_fen' in quote) {
    nint(quote.difference_refund_fee_fen, 'difference_refund_fee_fen', 0)
  }
  if ('difference_fee_rule_version' in quote) {
    nstr(quote.difference_fee_rule_version, 'difference_fee_rule_version')
  }
  if ('difference_fee_rule_source' in quote) {
    nstr(quote.difference_fee_rule_source, 'difference_fee_rule_source')
  }
  const feeFen = nint(quote.fee_fen, 'fee_fen', 0)
  const changeFeeFen = nint(quote.change_fee_fen, 'change_fee_fen', 0)
  const differenceRefundFeeFen = nint(
    quote.difference_refund_fee_fen, 'difference_refund_fee_fen', 0,
  )
  if (feeFen !== null) {
    if (changeFeeFen === null || differenceRefundFeeFen === null) {
      throw fail('待确认改签报价手续费构成')
    }
    if (feeFen !== changeFeeFen + differenceRefundFeeFen) {
      throw fail('待确认改签报价 fee_fen')
    }
  }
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
    feeFen,
    totalAmountFen: nint(quote.total_amount_fen, 'total_amount_fen', 0),
    differenceFen: nint(quote.difference_fen, 'difference_fen'),
    changeFeeFen,
    differenceRefundFeeFen,
    ticketCount: nint(quote.ticket_count, 'ticket_count', 0),
    passengerCount: nint(quote.passenger_count, 'passenger_count', 0),
    ruleVersion: nstr(quote.fee_rule_version, 'fee_rule_version'),
    ruleSource: nstr(quote.fee_rule_source, 'fee_rule_source'),
    differenceFeeRuleVersion: nstr(
      quote.difference_fee_rule_version, 'difference_fee_rule_version',
    ),
    differenceFeeRuleSource: nstr(
      quote.difference_fee_rule_source, 'difference_fee_rule_source',
    ),
    impactSummary: nstr(quote.impact_summary, 'impact_summary'),
    sources: arr(quote.sources, 'sources').map(item => oneOf(item, SOURCES, 'sources')),
    segmentPositions: arr(quote.segment_positions, 'segment_positions').map(item =>
      int(item, 'segment_positions', 1),
    ),
  }
}

export function parseConversationPendingChange(
  value: unknown,
  conversationId: string,
): PendingChange | null {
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
