import {describe, expect, it} from 'vitest'
import type {OrderDetail, OrderTicket} from '../services/orders'
import type {PendingChange} from '../services/changeProtocol'
import type {ChangeEstimate} from '../services/changeProtocol'
import {
  buildChangeReplacements,
  changeEstimateCanSubmit,
  changeEstimateBadge,
  changeFeeBreakdownText,
  changeSucceeded,
  changeTicketGroups,
  confirmChangeGate,
  differenceFeeRuleText,
  differenceText,
  pendingChangeStatusLabel,
  selectableChangeTickets,
  settlementText,
  toggleChangeTicket,
} from './changeModel'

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
    ticket({ticketId: 'tk3', passengerId: 'p2', passengerName: '小王', passengerPosition: 2, segmentPosition: 2, legPosition: 2, status: 'CHANGED'}),
    ticket({ticketId: 'tk4', passengerId: 'p2', passengerName: '小王', passengerPosition: 2, segmentPosition: 2, legPosition: 2, status: 'ISSUED', replacesTicketId: 'tk2'}),
  ],
} as OrderDetail
const estimate = {
  orderId: 'o1', action: 'CHANGE', items: [], totalFeeFen: 0,
  totalChangeFeeFen: 0, totalDifferenceRefundFeeFen: 0,
  totalPriceDifferenceFen: 2000, totalSettlementFen: 2000,
  settlementDirection: 'PAY', feeRuleVersion: 'v1', feeRuleSource: 's',
  differenceFeeRuleVersion: null, differenceFeeRuleSource: null,
  changeSegments: [], reasonCode: null, message: null,
  changeImpact: {
    ticketIds: ['tk1'], ticketCount: 1, passengerCount: 1, segmentPositions: [1],
    orderStatusBefore: 'ISSUED', orderStatusAfter: 'ISSUED',
    localInventoryRestorations: [], localInventoryDeductions: [],
    onlineSnapshotOnly: false, modifiesOnlineInventory: false,
    realPayment: false, summary: '影响摘要',
  },
} as ChangeEstimate
const pending = {
  conversationId: 'c1', operationId: 'op1', status: 'PENDING', targets: ['tk1'],
  confirmed: false, expiresAt: null, orderId: 'o1', orderNumber: 'RM-ABC',
  feeFen: 0, totalAmountFen: 2000, differenceFen: 2000,
  changeFeeFen: 0, differenceRefundFeeFen: 0, ticketCount: 1,
  passengerCount: 1, ruleVersion: 'v1', ruleSource: 's', differenceFeeRuleVersion: null,
  differenceFeeRuleSource: null, impactSummary: '影响',
  sources: [], segmentPositions: [1],
} as PendingChange

describe('正式订单中心改签纯逻辑', () => {
  it('仅列出可改签 ISSUED 且未被替换票据并按乘车人区间分组', () => {
    expect(selectableChangeTickets(detail).map(item => item.ticketId)).toEqual(['tk1', 'tk2'])
    const groups = changeTicketGroups(detail)
    expect(groups).toHaveLength(2)
    expect(groups[1].passengerName).toBe('小王')
    expect(groups[1].selectableIds).toEqual(['tk2'])
    expect(toggleChangeTicket(['tk1'], 'tk2')).toEqual(['tk1', 'tk2'])
    expect(toggleChangeTicket(['tk1', 'tk2'], 'tk1')).toEqual(['tk2'])
  })

  it('试算未知条件不可提交、结算文案、确认文字与状态门控', () => {
    expect(changeEstimateCanSubmit(estimate)).toBe(true)
    expect(changeEstimateCanSubmit({...estimate, totalFeeFen: null})).toBe(false)
    expect(changeEstimateCanSubmit({...estimate, changeImpact: null})).toBe(false)
    expect(changeEstimateCanSubmit({...estimate, reasonCode: 'INVENTORY_INSUFFICIENT'})).toBe(false)
    expect(settlementText(2000)).toContain('应补')
    expect(settlementText(-2000)).toContain('应退')
    expect(settlementText(0)).toContain('无需补退')
    expect(settlementText(null)).toBe('待核实')
    expect(differenceText(2000)).toContain('新票高')
    expect(differenceText(-2000)).toContain('新票低')
    expect(changeEstimateBadge({...estimate, totalFeeFen: null})).toContain('未报确定金额')
    expect(confirmChangeGate(pending, '确认', false).enabled).toBe(false)
    expect(confirmChangeGate(pending, '确认改签', false).enabled).toBe(true)
    expect(confirmChangeGate({...pending, status: 'EXPIRED'}, '确认改签', false).enabled).toBe(false)
    expect(confirmChangeGate(pending, '确认改签', true).enabled).toBe(false)
    expect(changeSucceeded({...pending, status: 'SUCCEEDED', confirmed: true})).toBe(true)
    expect(changeSucceeded({...pending, status: 'SUCCEEDED', confirmed: false})).toBe(false)
    expect(pendingChangeStatusLabel('PENDING')).toContain('待文字确认')
    expect(pendingChangeStatusLabel('INVALIDATED')).toContain('重新试算')
    expect(changeFeeBreakdownText(200, 300)).toContain('改签手续费 ¥2')
    expect(changeFeeBreakdownText(200, 300)).toContain('差额退票费 ¥3')
    expect(changeFeeBreakdownText(null, 300)).toContain('待核实')
    expect(differenceFeeRuleText(null, null)).toContain('未使用')
    expect(differenceFeeRuleText('12306-window-refund@2026-12-20#qa-5', '售票窗口退票'))
      .toContain('12306-window-refund@2026-12-20#qa-5')
  })

  it('逐票独立选择替代车次：每张票按自己的选择构造，缺任一票返回空', () => {
    const candidates = {
      tk1: [{
        candidateId: 'cand-a', trainNumber: 'G1', trainType: 'G',
        originStation: station,
        destinationStation: {id: 's2', stationCode: 'AOH', name: '上海虹桥', city: '上海'},
        departureAt: '2026-12-26T00:00:00Z', arrivalAt: '2026-12-26T04:00:00Z',
        durationMinutes: 240, seatType: 'SECOND_CLASS', priceFen: 10000,
        remaining: 5, source: 'LOCAL_SIMULATED', queriedAt: '2026-12-20T02:00:00Z',
      }],
      tk2: [{
        candidateId: 'cand-b', trainNumber: 'G2', trainType: 'G',
        originStation: station,
        destinationStation: {id: 's2', stationCode: 'AOH', name: '上海虹桥', city: '上海'},
        departureAt: '2026-12-26T05:00:00Z', arrivalAt: '2026-12-26T09:00:00Z',
        durationMinutes: 240, seatType: 'FIRST_CLASS', priceFen: 16000,
        remaining: 2, source: 'LOCAL_SIMULATED', queriedAt: '2026-12-20T02:00:00Z',
      }],
    }
    const chosen = {
      tk1: 'cand-a|SECOND_CLASS',
      tk2: 'cand-b|FIRST_CLASS',
    }
    expect(buildChangeReplacements(['tk1', 'tk2'], chosen, candidates)).toEqual({
      replacements: [
        {ticketId: 'tk1', candidateId: 'cand-a', seatType: 'SECOND_CLASS'},
        {ticketId: 'tk2', candidateId: 'cand-b', seatType: 'FIRST_CLASS'},
      ],
      missingTicketIds: [],
    })
    expect(buildChangeReplacements(['tk1', 'tk2'], {tk1: 'cand-a|SECOND_CLASS'}, candidates))
      .toEqual({replacements: null, missingTicketIds: ['tk2']})
    expect(buildChangeReplacements(
      ['tk2'],
      {tk2: 'cand-a|SECOND_CLASS'},
      candidates,
    )).toEqual({replacements: null, missingTicketIds: ['tk2']})
    expect(buildChangeReplacements([], {}, {})).toEqual({
      replacements: null,
      missingTicketIds: [],
    })
  })
})
