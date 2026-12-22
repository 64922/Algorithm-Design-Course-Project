import {describe, expect, it} from 'vitest'
import type {OrderDetail, OrderTicket} from '../services/orders'
import {
  sameTicketBatch,
  type PendingRefund,
  type RefundEstimate,
} from '../services/refundProtocol'
import {
  confirmGate,
  estimateCanSubmit,
  estimateFeeText,
  pendingRefundStatusLabel,
  refundSucceeded,
  refundTicketGroups,
  selectableRefundTickets,
  toggleTicketSelection,
} from './refundModel'

const station = {id: 's1', stationCode: 'HKN', name: '汉口', city: '武汉'}
function ticket(overrides: Partial<OrderTicket>): OrderTicket {
  return {
    ticketId: 'tk1',
    orderId: 'o1',
    passengerId: 'p1',
    passengerName: '本人',
    passengerPosition: 1,
    status: 'ISSUED',
    priceFen: 10000,
    issuedAt: '2026-12-20T02:00:00Z',
    replacesTicketId: null,
    tripId: 't1',
    tripTitle: '武汉至上海往返',
    segmentPosition: 1,
    legPosition: 1,
    candidateId: 'c1',
    trainNumber: 'G1022',
    trainType: 'G',
    originStation: station,
    destinationStation: {id: 's2', stationCode: 'AOH', name: '上海虹桥', city: '上海'},
    departureAt: '2026-12-25T00:00:00Z',
    arrivalAt: '2026-12-25T04:00:00Z',
    durationMinutes: 240,
    seatType: 'SECOND_CLASS',
    source: 'LOCAL_SIMULATED',
    queriedAt: '2026-12-20T02:00:00Z',
    ...overrides,
  }
}
const detail = {
  orderId: 'o1', orderNumber: 'RM-ABC', status: 'ISSUED',
  createdAt: '2026-12-20T02:00:00Z', tripId: 't1', title: '武汉 ⇄ 上海',
  routeCities: ['武汉', '上海', '武汉'], departureDate: '2026-12-25',
  endDate: '2026-12-26', passengerNames: ['本人', '小王'], ticketCount: 4,
  totalAmountFen: 40000, history: [],
  tickets: [
    ticket({ticketId: 'tk1', passengerId: 'p1', passengerName: '本人', segmentPosition: 1}),
    ticket({ticketId: 'tk2', passengerId: 'p2', passengerName: '小王', passengerPosition: 2, segmentPosition: 2}),
    ticket({ticketId: 'tk3', passengerId: 'p2', passengerName: '小王', passengerPosition: 2, segmentPosition: 2, legPosition: 2, status: 'REFUNDED'}),
  ],
} as OrderDetail
const estimate = {
  orderId: 'o1', action: 'REFUND', items: [], totalFeeFen: 1000, totalRefundFen: 9000,
  feeRuleVersion: 'v1', feeRuleSource: 's', segments: [], impact: {
    ticketIds: ['tk1'], ticketCount: 1, passengerCount: 1, segmentPositions: [1],
    orderStatusBefore: 'ISSUED', orderStatusAfter: 'PARTIALLY_REFUNDED',
    localInventoryRestorations: [], onlineSnapshotOnly: false,
    modifiesOnlineInventory: false, realPayment: false, summary: '影响摘要',
  }, reasonCode: null, message: null,
} as RefundEstimate
const pending = {
  conversationId: 'c1', operationId: 'op1', status: 'PENDING', targets: ['tk1'],
  confirmed: false, expiresAt: null, orderId: 'o1', orderNumber: 'RM-ABC',
  feeFen: 1000, totalAmountFen: 9000, ticketCount: 1, passengerCount: 1,
  ruleVersion: 'v1', ruleSource: 's', impactSummary: '影响', sources: [],
  segmentPositions: [1],
} as PendingRefund

describe('正式订单中心退票纯逻辑', () => {
  it('仅列出 ISSUED 票据并按乘车人区间分组，支持逐票与整段切换', () => {
    expect(selectableRefundTickets(detail).map(item => item.ticketId)).toEqual(['tk1', 'tk2'])
    const groups = refundTicketGroups(detail)
    expect(groups).toHaveLength(2)
    expect(groups[1].passengerName).toBe('小王')
    expect(groups[1].selectableIds).toEqual(['tk2'])
    expect(toggleTicketSelection(['tk1'], 'tk2')).toEqual(['tk1', 'tk2'])
    expect(toggleTicketSelection(['tk1', 'tk2'], 'tk1')).toEqual(['tk2'])
  })

  it('试算未知费率不可提交、金额显示待核实、确认文字与状态门控', () => {
    expect(estimateCanSubmit(estimate)).toBe(true)
    expect(estimateCanSubmit({...estimate, totalFeeFen: null})).toBe(false)
    expect(estimateCanSubmit({...estimate, impact: null})).toBe(false)
    expect(estimateFeeText(null)).toBe('待核实')
    expect(estimateFeeText(1000)).toContain('10')
    expect(confirmGate(pending, '确认', false).enabled).toBe(false)
    expect(confirmGate(pending, '确认退票', false).enabled).toBe(true)
    expect(confirmGate({...pending, status: 'EXPIRED'}, '确认退票', false).enabled).toBe(false)
    expect(confirmGate(pending, '确认退票', true).enabled).toBe(false)
    expect(refundSucceeded({...pending, status: 'SUCCEEDED', confirmed: true})).toBe(true)
    expect(refundSucceeded({...pending, status: 'SUCCEEDED', confirmed: false})).toBe(false)
    expect(pendingRefundStatusLabel('PENDING')).toContain('待文字确认')
    expect(pendingRefundStatusLabel('INVALIDATED')).toContain('重新试算')
    expect(sameTicketBatch(['tk2', 'tk1'], ['tk1', 'tk2'])).toBe(true)
    expect(sameTicketBatch(['tk1'], ['tk1', 'tk2'])).toBe(false)
    expect(sameTicketBatch(['tk1', 'tk1'], ['tk1', 'tk2'])).toBe(false)
  })
})
