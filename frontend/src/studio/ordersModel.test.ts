import {describe, expect, it} from 'vitest'
import type {OrderSummary} from '../services/orders'
import {
  eventLabel,
  filterOrders,
  orderEndDate,
  orderSourceLabel,
  orderStatusLabel,
  seatTypeLabel,
  shanghaiToday,
  ticketStatusLabel,
} from './ordersModel'

function sample(overrides: Partial<OrderSummary> = {}): OrderSummary {
  return {
    orderId: 'o1',
    orderNumber: 'RM-ABC123',
    status: 'ISSUED',
    createdAt: '2026-12-20T02:00:00Z',
    tripId: 't1',
    title: '武汉 ⇄ 上海',
    routeCities: ['武汉', '上海', '武汉'],
    departureDate: '2026-12-25',
    endDate: '2026-12-26',
    passengerNames: ['本人', '小王'],
    ticketCount: 4,
    totalAmountFen: 100000,
    ...overrides,
  }
}

describe('订单中心视图纯逻辑', () => {
  const items = [
    sample(),
    sample({
      orderId: 'o2', orderNumber: 'RM-DEF456', title: '成都 → 重庆',
      routeCities: ['成都', '重庆'], departureDate: '2026-12-18', endDate: '2026-12-18',
      passengerNames: ['小李'], status: 'REFUNDED',
    }),
  ]

  it('按订单号/标题/城市/乘车人搜索并支持全部/近期/历史筛选', () => {
    const base = {today: '2026-12-21'}
    expect(filterOrders(items, {query: '', filter: 0, ...base})).toHaveLength(2)
    expect(filterOrders(items, {query: 'rm-abc', filter: 0, ...base}).map(i => i.orderId))
      .toEqual(['o1'])
    expect(filterOrders(items, {query: '成都', filter: 0, ...base}).map(i => i.orderId))
      .toEqual(['o2'])
    expect(filterOrders(items, {query: '小王', filter: 0, ...base}).map(i => i.orderId))
      .toEqual(['o1'])
    expect(filterOrders(items, {query: '武汉 ⇄', filter: 0, ...base}).map(i => i.orderId))
      .toEqual(['o1'])
    expect(filterOrders(items, {query: '', filter: 1, ...base}).map(i => i.orderId))
      .toEqual(['o1'])
    expect(filterOrders(items, {query: '', filter: 2, ...base}).map(i => i.orderId))
      .toEqual(['o2'])
    expect(filterOrders(items, {query: '不存在', filter: 0, ...base})).toEqual([])
    expect(orderEndDate(items[0])).toBe('2026-12-26')
    expect(orderEndDate(sample({endDate: null}))).toBe('2026-12-25')
  })

  it('按 Asia/Shanghai 计算当天并展示票状态/订单状态/席别/来源/事件标签', () => {
    expect(shanghaiToday(new Date('2026-12-20T16:30:00Z'))).toBe('2026-12-21')
    expect(shanghaiToday(new Date('2026-12-20T15:59:00Z'))).toBe('2026-12-20')
    expect(ticketStatusLabel('ISSUED')).toBe('已出票')
    expect(ticketStatusLabel('REFUNDED')).toBe('已退票')
    expect(ticketStatusLabel('CHANGED')).toBe('已改签')
    expect(ticketStatusLabel('COMPLETED')).toBe('已乘车')
    expect(orderStatusLabel('PARTIALLY_REFUNDED')).toBe('部分退票')
    expect(orderStatusLabel('COMPLETED')).toBe('已完成')
    expect(seatTypeLabel('SECOND_CLASS')).toBe('二等座')
    expect(seatTypeLabel('UNKNOWN_SEAT')).toBe('UNKNOWN_SEAT')
    expect(orderSourceLabel('LOCAL_SIMULATED')).toBe('本地模拟')
    expect(orderSourceLabel('ONLINE_JISU')).toBe('在线查询')
    expect(eventLabel('BOOKING_ISSUED')).toBe('模拟出票')
    expect(eventLabel('OTHER')).toBe('订单操作')
  })
})
