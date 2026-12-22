import {describe, expect, it, vi} from 'vitest'
import type {FetchLike} from './conversations'
import {
  cancelRefund,
  confirmRefund,
  estimateRefund,
  hasUnknownRefundFee,
  isConfirmRefundText,
  parseConversationPendingRefund,
  parseRefundEstimate,
  submitRefundRequest,
} from './refunds'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

const itemRaw = {
  ticket_id: 'tk1',
  fee_fen: 1000,
  rule_version: '12306-window-refund@2026-12-20#qa-5',
  passenger_name: '小王',
  passenger_position: 2,
  segment_position: 2,
  leg_position: 1,
  train_number: 'G1022',
  origin_station_name: '上海虹桥',
  destination_station_name: '武汉',
  departure_at: '2026-12-26T00:00:00Z',
  seat_type: 'SECOND_CLASS',
  source: 'LOCAL_SIMULATED',
  price_fen: 10000,
  refund_amount_fen: 9000,
  reason_code: null,
  message: null,
  change_fee_fen: null,
  difference_refund_fee_fen: null,
}
const segmentRaw = {
  segment_position: 2,
  leg_positions: [1],
  ticket_ids: ['tk1'],
  passenger_names: ['小王'],
  ticket_count: 1,
  total_price_fen: 10000,
  total_fee_fen: 1000,
  total_refund_fen: 9000,
  summary: '第 2 段：1 张票（小王），票价合计 ¥100.00，手续费 ¥10.00，应退 ¥90.00',
}
const restorationRaw = {
  service_id: 's1',
  candidate_id: 's1',
  seat_type: 'SECOND_CLASS',
  segment_position: 2,
  leg_position: 1,
  restore_count: 1,
}
const impactRaw = {
  ticket_ids: ['tk1'],
  ticket_count: 1,
  passenger_count: 1,
  segment_positions: [2],
  order_status_before: 'ISSUED',
  order_status_after: 'PARTIALLY_REFUNDED',
  local_inventory_restorations: [restorationRaw],
  online_snapshot_only: false,
  modifies_online_inventory: false,
  real_payment: false,
  summary: '将退 1 张模拟车票（1 人），订单状态：已出票 → 部分退票',
}
const estimateRaw = {
  order_id: 'o1',
  action: 'REFUND',
  items: [itemRaw],
  total_fee_fen: 1000,
  total_refund_fen: 9000,
  fee_rule_version: '12306-window-refund@2026-12-20#qa-5',
  fee_rule_source: '售票窗口退票（中国铁路12306网站，版本 2026-12-20，问答 5）',
  segments: [segmentRaw],
  impact: impactRaw,
  reason_code: null,
  message: null,
  total_change_fee_fen: null,
  total_difference_refund_fee_fen: null,
  difference_fee_rule_version: null,
  difference_fee_rule_source: null,
}
const pendingRaw = {
  operation_id: 'op1',
  operation_type: 'REFUND',
  status: 'PENDING',
  targets: ['tk1'],
  quote: {
    quote_type: 'REFUND',
    fee_fen: 1000,
    total_amount_fen: 9000,
    difference_fen: null,
    status: 'PENDING',
    order_id: 'o1',
    order_number: 'RM-ABC',
    fee_rule_version: '12306-window-refund@2026-12-20#qa-5',
    fee_rule_source: '售票窗口退票',
    ticket_count: 1,
    passenger_count: 1,
    sources: ['LOCAL_SIMULATED'],
    segment_positions: [2],
    impact_summary: '将退 1 张模拟车票',
    plan_id: null,
    revision: null,
    option_id: null,
  },
  expected_revision: 1,
  expires_at: '2026-12-20T02:10:00Z',
  confirmed: false,
}
const conversationDetail = {
  id: 'c1',
  title: '订单退票',
  created_at: '2026-12-20T02:00:00Z',
  updated_at: '2026-12-20T02:00:00Z',
  state: {
    focus: {working_memory: {pending_operation: pendingRaw}},
    slots: {},
    summary: null,
    result_refs: [],
    revision: 1,
  },
}
const runSnapshot = {
  id: 'r1',
  conversation_id: 'c1',
  status: 'COMPLETED',
  message_id: 'm1',
  assistant_message_id: 'm2',
  last_sequence: 3,
  started_at: '2026-12-20T02:00:00Z',
  finished_at: '2026-12-20T02:00:01Z',
  token_usage: null,
  error_code: null,
  result: null,
}

describe('正式退票协议解析', () => {
  it('严格解析试算明细/分段/影响与待确认退票报价', () => {
    const estimate = parseRefundEstimate(estimateRaw)
    expect(estimate.orderId).toBe('o1')
    expect(estimate.items[0].ticketId).toBe('tk1')
    expect(estimate.items[0].feeFen).toBe(1000)
    expect(estimate.totalRefundFen).toBe(9000)
    expect(estimate.impact?.orderStatusAfter).toBe('PARTIALLY_REFUNDED')
    expect(estimate.impact?.localInventoryRestorations[0].restoreCount).toBe(1)
    expect(hasUnknownRefundFee(estimate)).toBe(false)
    const unknown = parseRefundEstimate({
      ...estimateRaw,
      total_fee_fen: null,
      total_refund_fen: null,
      items: [{...itemRaw, fee_fen: null, refund_amount_fen: null, reason_code: 'REFUND_RULE_UNAVAILABLE'}],
      reason_code: 'REFUND_RULE_UNAVAILABLE',
    })
    expect(hasUnknownRefundFee(unknown)).toBe(true)
    for (const bad of [
      null,
      {...estimateRaw, extra: 1},
      {...estimateRaw, action: 'CHANGE'},
      {...estimateRaw, items: [{...itemRaw, extra: 1}]},
      {...estimateRaw, items: [{...itemRaw, fee_fen: -1}]},
      {...estimateRaw, items: [{...itemRaw, seat_type: 'UNKNOWN'}]},
      {...estimateRaw, segments: [{...segmentRaw, ticket_count: 0}]},
      {...estimateRaw, impact: {...impactRaw, modifies_online_inventory: 'no'}},
    ]) {
      expect(() => parseRefundEstimate(bad)).toThrow()
    }
    const pending = parseConversationPendingRefund(conversationDetail, 'c1')
    expect(pending?.operationId).toBe('op1')
    expect(pending?.targets).toEqual(['tk1'])
    expect(pending?.feeFen).toBe(1000)
    expect(pending?.totalAmountFen).toBe(9000)
    expect(pending?.status).toBe('PENDING')
    expect(parseConversationPendingRefund({id: 'c1', state: {focus: {}}}, 'c1')).toBeNull()
    expect(parseConversationPendingRefund({
      ...conversationDetail,
      state: {focus: {working_memory: {pending_operation: {...pendingRaw, operation_type: 'BOOKING'}}}},
    }, 'c1')).toBeNull()
    expect(() => parseConversationPendingRefund({
      ...conversationDetail,
      state: {focus: {working_memory: {pending_operation: {...pendingRaw, status: 'BOGUS'}}}},
    }, 'c1')).toThrow()
    expect(isConfirmRefundText(' 确认退票 ')).toBe(true)
    expect(isConfirmRefundText('确认')).toBe(false)
    expect(isConfirmRefundText('确认模拟退票')).toBe(false)
  })

  it('estimateRefund 注入 fetchImpl、严格校验且保留 API 错误', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      if (input.includes('/missing/')) {
        return jsonResponse({
          error: {code: 'ORDER_NOT_FOUND', message: '订单不存在', retryable: false, request_id: 'r1'},
        }, 404)
      }
      return jsonResponse(estimateRaw)
    }
    const estimate = await estimateRefund('o1', ['tk1'], fetchImpl)
    expect(estimate.totalFeeFen).toBe(1000)
    expect(calls[0].input).toBe('/api/orders/o1/refund-estimate')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ticket_ids: ['tk1']})
    await expect(estimateRefund('missing', ['tk1'], fetchImpl)).rejects.toMatchObject({
      status: 404,
      code: 'ORDER_NOT_FOUND',
      message: '订单不存在',
    })
  })
})

describe('退票会话标准路径编排', () => {
  function routingFetch(options: {pending?: unknown; reply?: string} = {}): {
    fetchImpl: FetchLike
    calls: {url: string; method: string; content?: string}[]
  } {
    const calls: {url: string; method: string; content?: string}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {}
      calls.push({url: input, method, content: typeof body.content === 'string' ? body.content : undefined})
      if (input === '/api/conversations' && method === 'POST') {
        return jsonResponse({
          id: 'c1', title: body.title ?? null,
          created_at: '2026-12-20T02:00:00Z', updated_at: '2026-12-20T02:00:00Z',
        }, 201)
      }
      if (input === '/api/conversations/c1/messages' && method === 'POST') {
        return jsonResponse({message_id: 'm1', run_id: 'r1', status: 'RUNNING'}, 202)
      }
      if (input === '/api/runs/r1') return jsonResponse(runSnapshot)
      if (input === '/api/conversations/c1') return jsonResponse(options.pending ?? conversationDetail)
      if (input === '/api/conversations/c1/messages') {
        return jsonResponse({
          items: [{
            id: 'm2', role: 'assistant', content: options.reply ?? '请核对退票报价',
            citations: [], status: 'COMPLETED', feedback: null,
            created_at: '2026-12-20T02:00:01Z',
          }],
        })
      }
      return jsonResponse({error: {code: 'NOT_FOUND', message: '不存在', retryable: false}}, 404)
    }
    return {fetchImpl, calls}
  }

  it('submitRefundRequest 经新会话消息准备报价且校验同一批目标票', async () => {
    const {fetchImpl, calls} = routingFetch()
    const result = await submitRefundRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, ['tk1'], fetchImpl,
    )
    expect(result.conversationId).toBe('c1')
    expect(result.pending?.operationId).toBe('op1')
    expect(result.pending?.status).toBe('PENDING')
    expect(calls.map(call => `${call.method} ${call.url}`)).toEqual([
      'POST /api/conversations',
      'POST /api/conversations/c1/messages',
      'GET /api/runs/r1',
      'GET /api/conversations/c1',
      'GET /api/conversations/c1/messages',
    ])
    expect(calls[1].content).toBe('申请退票 订单号 RM-ABC 车票 tk1')
    expect(calls.some(call => call.method !== 'GET' && call.url.includes('/orders'))).toBe(false)
    await expect(submitRefundRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, [], fetchImpl,
    )).rejects.toMatchObject({code: 'INVALID_REQUEST'})
    const wrongTargets = routingFetch({
      pending: {
        ...conversationDetail,
        state: {focus: {working_memory: {pending_operation: {...pendingRaw, targets: ['tk2']}}}},
      },
    })
    await expect(submitRefundRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, ['tk1'], wrongTargets.fetchImpl,
    )).rejects.toMatchObject({code: 'REFUND_NOT_READY'})
  })

  it('confirmRefund 仅接受精确确认文字并经会话消息发送，cancelRefund 发送取消', async () => {
    const {fetchImpl, calls} = routingFetch()
    const blocked = vi.fn<FetchLike>()
    await expect(confirmRefund('c1', '确认', blocked)).rejects.toMatchObject({
      code: 'CONFIRM_TEXT_REQUIRED',
    })
    expect(blocked).not.toHaveBeenCalled()
    const confirmed = await confirmRefund('c1', ' 确认退票 ', fetchImpl)
    expect(confirmed.runStatus).toBe('COMPLETED')
    expect(calls[0].url).toBe('/api/conversations/c1/messages')
    expect(calls[0].content).toBe('确认退票')
    const cancelled = await cancelRefund('c1', routingFetch().fetchImpl)
    expect(cancelled.conversationId).toBe('c1')
    const cancelCalls = routingFetch()
    await cancelRefund('c1', cancelCalls.fetchImpl)
    expect(cancelCalls.calls[0].content).toBe('取消')
  })
})
