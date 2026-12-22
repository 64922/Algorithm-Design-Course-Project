import {describe, expect, it, vi} from 'vitest'
import type {FetchLike} from './conversations'
import {
  cancelChange,
  confirmChange,
  estimateChange,
  hasUnknownChangeFee,
  isConfirmChangeText,
  listChangeCandidates,
  parseChangeCandidateList,
  parseChangeEstimate,
  parseConversationPendingChange,
  submitChangeRequest,
} from './changes'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

const candidateRaw = {
  candidate_id: 'cand1',
  train_number: 'G1022',
  train_type: 'G',
  origin_station: {id: 's1', station_code: 'AOH', name: '上海虹桥', city: '上海'},
  destination_station: {id: 's2', station_code: 'WHN', name: '武汉', city: '武汉'},
  departure_at: '2026-12-26T00:00:00Z',
  arrival_at: '2026-12-26T04:00:00Z',
  duration_minutes: 240,
  seat_type: 'SECOND_CLASS',
  price_fen: 10000,
  remaining: 5,
  source: 'LOCAL_SIMULATED',
  queried_at: '2026-12-20T02:00:00Z',
}
const itemRaw = {
  ticket_id: 'tk1',
  fee_fen: 0,
  rule_version: '12306-window-endorse@2026-12-20#qa-9',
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
  refund_amount_fen: null,
  reason_code: null,
  message: null,
  new_price_fen: 12000,
  change_fee_fen: 0,
  difference_refund_fee_fen: 0,
  price_difference_fen: 2000,
  settlement_fen: 2000,
  new_candidate_id: 'cand1',
  new_train_number: 'G3096',
  new_train_type: 'G',
  new_origin_station_name: '上海虹桥',
  new_destination_station_name: '武汉',
  new_departure_at: '2026-12-27T00:00:00Z',
  new_arrival_at: '2026-12-27T04:00:00Z',
  new_seat_type: 'SECOND_CLASS',
  new_source: 'LOCAL_SIMULATED',
}
const segmentRaw = {
  segment_position: 2,
  leg_positions: [1],
  ticket_ids: ['tk1'],
  passenger_names: ['小王'],
  ticket_count: 1,
  total_old_price_fen: 10000,
  total_new_price_fen: 12000,
  total_fee_fen: 0,
  total_price_difference_fen: 2000,
  total_settlement_fen: 2000,
  summary: '第 2 段：改签 1 张票（小王），原票合计 ¥100.00，新票合计 ¥120.00',
}
const restorationRaw = {
  service_id: 's1',
  candidate_id: 's1',
  seat_type: 'SECOND_CLASS',
  segment_position: 2,
  leg_position: 1,
  restore_count: 1,
}
const deductionRaw = {
  service_id: 'cand1',
  candidate_id: 'cand1',
  seat_type: 'SECOND_CLASS',
  segment_position: 2,
  leg_position: 1,
  passenger_count: 1,
}
const impactRaw = {
  ticket_ids: ['tk1'],
  ticket_count: 1,
  passenger_count: 1,
  segment_positions: [2],
  order_status_before: 'ISSUED',
  order_status_after: 'ISSUED',
  local_inventory_restorations: [restorationRaw],
  local_inventory_deductions: [deductionRaw],
  online_snapshot_only: false,
  modifies_online_inventory: false,
  real_payment: false,
  summary: '将改签 1 张模拟车票（1 人），订单状态：已出票 → 已出票',
}
const estimateRaw = {
  order_id: 'o1',
  action: 'CHANGE',
  items: [itemRaw],
  total_fee_fen: 0,
  total_refund_fen: null,
  fee_rule_version: '12306-window-endorse@2026-12-20#qa-9',
  fee_rule_source: '改签（中国铁路12306网站，版本 2026-12-20，问答 9（原文段落 1-7））',
  segments: [],
  impact: null,
  reason_code: null,
  message: null,
  total_change_fee_fen: 0,
  total_difference_refund_fee_fen: 0,
  difference_fee_rule_version: null,
  difference_fee_rule_source: null,
  total_price_difference_fen: 2000,
  total_settlement_fen: 2000,
  settlement_direction: 'PAY',
  change_segments: [segmentRaw],
  change_impact: impactRaw,
}
const pendingRaw = {
  operation_id: 'op1',
  operation_type: 'CHANGE',
  status: 'PENDING',
  targets: ['tk1'],
  quote: {
    quote_type: 'CHANGE',
    fee_fen: 0,
    total_amount_fen: 2000,
    difference_fen: 2000,
    change_fee_fen: 0,
    difference_refund_fee_fen: 0,
    difference_fee_rule_version: null,
    difference_fee_rule_source: null,
    status: 'PENDING',
    order_id: 'o1',
    order_number: 'RM-ABC',
    fee_rule_version: '12306-window-endorse@2026-12-20#qa-9',
    fee_rule_source: '改签',
    ticket_count: 1,
    passenger_count: 1,
    sources: ['LOCAL_SIMULATED'],
    segment_positions: [2],
    impact_summary: '将改签 1 张模拟车票',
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
  title: '订单改签',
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

describe('正式改签协议解析', () => {
  it('严格解析候选、试算明细与待确认改签报价', () => {
    const candidates = parseChangeCandidateList({
      order_id: 'o1', ticket_id: 'tk1', items: [candidateRaw],
    })
    expect(candidates.items[0].candidateId).toBe('cand1')
    expect(candidates.items[0].priceFen).toBe(10000)
    const estimate = parseChangeEstimate(estimateRaw)
    expect(estimate.action).toBe('CHANGE')
    expect(estimate.items[0].newPriceFen).toBe(12000)
    expect(estimate.items[0].settlementFen).toBe(2000)
    expect(estimate.totalSettlementFen).toBe(2000)
    expect(estimate.settlementDirection).toBe('PAY')
    expect(estimate.changeImpact?.localInventoryDeductions[0].passengerCount).toBe(1)
    expect(hasUnknownChangeFee(estimate)).toBe(false)
    const unknown = parseChangeEstimate({
      ...estimateRaw,
      total_fee_fen: null,
      total_change_fee_fen: null,
      total_difference_refund_fee_fen: null,
      total_price_difference_fen: null,
      total_settlement_fen: null,
      settlement_direction: null,
      difference_fee_rule_version: null,
      difference_fee_rule_source: null,
      items: [{
        ...itemRaw,
        fee_fen: null,
        change_fee_fen: null,
        difference_refund_fee_fen: null,
        price_difference_fen: null,
        settlement_fen: null,
        new_price_fen: null,
        reason_code: 'CHANGE_RULE_UNAVAILABLE',
      }],
      change_impact: null,
      reason_code: 'CHANGE_RULE_UNAVAILABLE',
    })
    expect(hasUnknownChangeFee(unknown)).toBe(true)
    for (const bad of [
      null,
      {...estimateRaw, extra: 1},
      {...estimateRaw, action: 'REFUND'},
      {...estimateRaw, items: [{...itemRaw, extra: 1}]},
      {...estimateRaw, items: [{...itemRaw, fee_fen: -1}]},
      {...estimateRaw, items: [{...itemRaw, change_fee_fen: 1}]},
      {...estimateRaw, total_change_fee_fen: 1},
      {...estimateRaw, settlement_direction: 'BOGUS'},
      {...estimateRaw, change_impact: {...impactRaw, modifies_online_inventory: 'no'}},
      {...estimateRaw, change_impact: {...impactRaw, local_inventory_deductions: [{...deductionRaw, passenger_count: 0}]}},
    ]) {
      expect(() => parseChangeEstimate(bad)).toThrow()
    }
    const pending = parseConversationPendingChange(conversationDetail, 'c1')
    expect(pending?.operationId).toBe('op1')
    expect(pending?.targets).toEqual(['tk1'])
    expect(pending?.feeFen).toBe(0)
    expect(pending?.differenceFen).toBe(2000)
    expect(pending?.totalAmountFen).toBe(2000)
    expect(pending?.changeFeeFen).toBe(0)
    expect(pending?.differenceRefundFeeFen).toBe(0)
    const composed = parseConversationPendingChange({
      ...conversationDetail,
      state: {
        focus: {
          working_memory: {
            pending_operation: {
              ...pendingRaw,
              quote: {
                ...pendingRaw.quote,
                fee_fen: 400,
                change_fee_fen: 200,
                difference_refund_fee_fen: 200,
                difference_fee_rule_version: '12306-window-refund@2026-12-20#qa-5',
                difference_fee_rule_source: '售票窗口退票',
              },
            },
          },
        },
      },
    }, 'c1')
    expect(composed?.feeFen).toBe(400)
    expect(composed?.changeFeeFen).toBe(200)
    expect(composed?.differenceRefundFeeFen).toBe(200)
    expect(composed?.differenceFeeRuleVersion).toBe(
      '12306-window-refund@2026-12-20#qa-5',
    )
    expect(() => parseChangeEstimate({
      ...estimateRaw,
      items: [{...itemRaw, change_fee_fen: 100, difference_refund_fee_fen: 100,
        fee_fen: 100}],
    })).toThrow()
    expect(() => parseConversationPendingChange({
      ...conversationDetail,
      state: {
        focus: {
          working_memory: {
            pending_operation: {
              ...pendingRaw,
              quote: {...pendingRaw.quote, fee_fen: 100, change_fee_fen: 0,
                difference_refund_fee_fen: 0},
            },
          },
        },
      },
    }, 'c1')).toThrow()
    expect(parseConversationPendingChange({
      ...conversationDetail,
      state: {focus: {working_memory: {pending_operation: {...pendingRaw, operation_type: 'REFUND'}}}},
    }, 'c1')).toBeNull()
    expect(isConfirmChangeText(' 确认改签 ')).toBe(true)
    expect(isConfirmChangeText('确认')).toBe(false)
    expect(isConfirmChangeText('确认模拟改签')).toBe(false)
  })

  it('候选与试算请求严格走只读 REST 并保留 API 错误', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      if (input.includes('change-candidates')) {
        return jsonResponse({order_id: 'o1', ticket_id: 'tk1', items: [candidateRaw]})
      }
      if (input.includes('/missing/')) {
        return jsonResponse({
          error: {code: 'ORDER_NOT_FOUND', message: '订单不存在', retryable: false, request_id: 'r1'},
        }, 404)
      }
      return jsonResponse(estimateRaw)
    }
    const candidates = await listChangeCandidates('o1', 'tk1', fetchImpl)
    expect(candidates.items).toHaveLength(1)
    expect(calls[0].input).toBe('/api/orders/o1/change-candidates?ticket_id=tk1')
    const estimate = await estimateChange('o1', [
      {ticketId: 'tk1', candidateId: 'cand1', seatType: 'SECOND_CLASS'},
    ], fetchImpl)
    expect(estimate.totalSettlementFen).toBe(2000)
    expect(calls[1].input).toBe('/api/orders/o1/change-estimate')
    expect(calls[1].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({
      ticket_ids: ['tk1'],
      replacements: [
        {ticket_id: 'tk1', candidate_id: 'cand1', seat_type: 'SECOND_CLASS'},
      ],
    })
    await expect(estimateChange('missing', [
      {ticketId: 'tk1', candidateId: 'cand1', seatType: 'SECOND_CLASS'},
    ], fetchImpl)).rejects.toMatchObject({status: 404, code: 'ORDER_NOT_FOUND'})
    await expect(estimateChange('o1', [], fetchImpl)).rejects.toMatchObject({
      code: 'INVALID_REQUEST',
    })
  })
})

describe('改签会话标准路径编排', () => {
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
            id: 'm2', role: 'assistant', content: options.reply ?? '请核对改签报价',
            citations: [], status: 'COMPLETED', feedback: null,
            created_at: '2026-12-20T02:00:01Z',
          }],
        })
      }
      return jsonResponse({error: {code: 'NOT_FOUND', message: '不存在', retryable: false}}, 404)
    }
    return {fetchImpl, calls}
  }

  it('submitChangeRequest 经新会话消息准备报价且校验同一批目标票', async () => {
    const {fetchImpl, calls} = routingFetch()
    const replacements = [
      {ticketId: 'tk1', candidateId: 'cand1', seatType: 'SECOND_CLASS'},
    ]
    const result = await submitChangeRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, replacements, fetchImpl,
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
    expect(calls[1].content).toBe(
      '申请改签 订单号 RM-ABC 车票 tk1 替代 cand1 席别 SECOND_CLASS',
    )
    await expect(submitChangeRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, [], fetchImpl,
    )).rejects.toMatchObject({code: 'INVALID_REQUEST'})
    const wrongTargets = routingFetch({
      pending: {
        ...conversationDetail,
        state: {focus: {working_memory: {pending_operation: {...pendingRaw, targets: ['tk2']}}}},
      },
    })
    await expect(submitChangeRequest(
      {orderId: 'o1', orderNumber: 'RM-ABC'}, replacements, wrongTargets.fetchImpl,
    )).rejects.toMatchObject({code: 'CHANGE_NOT_READY'})
  })

  it('confirmChange 仅接受精确确认文字并经会话消息发送，cancelChange 发送取消', async () => {
    const {fetchImpl, calls} = routingFetch()
    const blocked = vi.fn<FetchLike>()
    await expect(confirmChange('c1', '确认', blocked)).rejects.toMatchObject({
      code: 'CONFIRM_TEXT_REQUIRED',
    })
    expect(blocked).not.toHaveBeenCalled()
    const confirmed = await confirmChange('c1', ' 确认改签 ', fetchImpl)
    expect(confirmed.runStatus).toBe('COMPLETED')
    expect(calls[0].url).toBe('/api/conversations/c1/messages')
    expect(calls[0].content).toBe('确认改签')
    const cancelCalls = routingFetch()
    const cancelled = await cancelChange('c1', cancelCalls.fetchImpl)
    expect(cancelled.conversationId).toBe('c1')
    expect(cancelCalls.calls[0].content).toBe('取消')
  })
})
