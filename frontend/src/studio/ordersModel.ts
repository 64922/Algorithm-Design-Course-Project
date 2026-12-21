// 正式订单中心纯逻辑：搜索、全部/近期/历史筛选、标签与日期格式化。
import type {OrderStatus, OrderSummary, TicketStatus} from '../services/orders'
import {sourceLabel} from '../services/canvas'

export type OrderFilter = 0 | 1 | 2
export const ORDER_FILTERS = ['全部订单', '近期行程', '历史行程'] as const

export function shanghaiToday(now = new Date()): string {
  if (Number.isNaN(now.getTime())) return ''
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now)
  const get = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find(item => item.type === type)?.value
  return `${get('year')}-${get('month')}-${get('day')}`
}

export function orderEndDate(item: OrderSummary): string {
  return item.endDate ?? item.departureDate ?? ''
}

export function filterOrders(
  items: OrderSummary[],
  options: {query: string; filter: OrderFilter; today: string},
): OrderSummary[] {
  const query = options.query.trim().toLowerCase()
  return items.filter(item => {
    if (options.filter === 1 && orderEndDate(item) < options.today) return false
    if (options.filter === 2 && orderEndDate(item) >= options.today) return false
    if (!query) return true
    return [item.orderNumber, item.title, ...item.routeCities, ...item.passengerNames]
      .some(value => value.toLowerCase().includes(query))
  })
}

export function ticketStatusLabel(status: TicketStatus): string {
  if (status === 'ISSUED') return '已出票'
  if (status === 'REFUNDED') return '已退票'
  if (status === 'CHANGED') return '已改签'
  return '已乘车'
}

export function orderStatusLabel(status: OrderStatus): string {
  if (status === 'ISSUED') return '已出票'
  if (status === 'PARTIALLY_REFUNDED') return '部分退票'
  if (status === 'REFUNDED') return '已退票'
  return '已完成'
}

const SEAT_LABELS: Record<string, string> = {
  BUSINESS_CLASS: '商务座',
  FIRST_CLASS: '一等座',
  SECOND_CLASS: '二等座',
  SOFT_SLEEPER: '软卧',
  HARD_SLEEPER: '硬卧',
  HARD_SEAT: '硬座',
  NO_SEAT: '无座',
}

export function seatTypeLabel(seatType: string): string {
  return SEAT_LABELS[seatType] ?? seatType
}

export function orderSourceLabel(source: string): string {
  return sourceLabel(source)
}

export function eventLabel(eventType: string): string {
  if (eventType === 'BOOKING_ISSUED') return '模拟出票'
  if (eventType === 'REFUND_SUCCEEDED') return '模拟退票'
  if (eventType === 'CHANGE_SUCCEEDED') return '模拟改签'
  return '订单操作'
}
