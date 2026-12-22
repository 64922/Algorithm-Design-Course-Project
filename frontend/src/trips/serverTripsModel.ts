// 正式“我的行程”纯逻辑：分类/搜索/排序/倒计时/比较指标与空态文案（可 Vitest 直接覆盖）。
import {formatYuan, type CanvasData} from '../services/canvas'
import type {TripDetail, TripListItem} from '../services/trips'
import type {OrderSummary} from '../services/orders'

export const TRIP_FILTERS = ['全部', '规划中', '待出发', '已结束'] as const
export type TripFilter = 0 | 1 | 2 | 3
export type TripState = 1 | 2 | 3 | 4 | 5
type TripTicketState = 'COMPLETED' | 'INCOMPLETE'
export type TripDisplayItem = TripListItem & {ticketState?: TripTicketState | 'UNKNOWN'}
type TripStatusItem = Pick<TripDisplayItem, 'status' | 'departureDate' | 'endDate' | 'ticketState'>

export function tripTicketStates(orders: OrderSummary[]): Map<string, TripTicketState> {
  const states = new Map<string, TripTicketState>()
  for (const {tripId, status} of orders) {
    if (tripId === null || status === 'REFUNDED') continue
    if (states.get(tripId) === 'INCOMPLETE') continue
    states.set(tripId, status === 'COMPLETED' ? 'COMPLETED' : 'INCOMPLETE')
  }
  return states
}

export function tripStatus(
  item: TripStatusItem,
  today: string,
): TripState {
  if (item.status === 'DRAFT') return 1
  if (item.ticketState === 'UNKNOWN') return 5
  if (item.ticketState === 'COMPLETED') return 3
  const first = item.departureDate ?? ''
  const last = item.endDate ?? first
  if (last && last < today && !item.ticketState) return 1
  if (first !== '' && first <= today && last >= today) return 4
  return 2
}

export function tripStateLabel(state: TripState): string {
  if (state === 5) return '票务状态待确认'
  return state === 1 ? '规划中' : state === 2 ? '待出发' : state === 3 ? '已结束' : '进行中'
}

export function tripBadgeLabel(
  item: TripStatusItem,
  today: string,
): string {
  const state = tripStatus(item, today)
  if (state === 4) return item.departureDate === today ? '今天出发' : '进行中'
  return tripStateLabel(state)
}

export function tripBannerLabel(
  item: TripStatusItem,
  today: string,
): string | null {
  const state = tripStatus(item, today)
  if (state === 4) return item.departureDate === today ? '今天出发' : '进行中'
  if (state !== 2) return null
  const days = countdownDays(item, today)
  if (days === null) return null
  return days === 0 ? '今天出发' : `距出发还有 ${days} 天`
}

export function matchesTripFilter(
  item: TripStatusItem,
  today: string,
  filter: TripFilter,
): boolean {
  if (filter === 0) return true
  const state = tripStatus(item, today)
  if (filter === 2) return state === 2 || state === 4
  return state === filter
}

export type TripQuery = {
  query: string
  filter: TripFilter
  sort: 0 | 1
  today: string
}

export function searchMatches(item: Pick<TripListItem, 'title' | 'cities'>, query: string): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  return [item.title, ...item.cities].some(value => value.toLowerCase().includes(needle))
}

export function filterTrips(items: TripDisplayItem[], options: TripQuery): TripDisplayItem[] {
  const filtered = items.filter(item =>
    matchesTripFilter(item, options.today, options.filter) &&
    searchMatches(item, options.query),
  )
  return [...filtered].sort((a, b) => {
    if (options.sort === 1) {
      return Date.parse(b.updatedAt) - Date.parse(a.updatedAt)
    }
    return (b.departureDate ?? '').localeCompare(a.departureDate ?? '')
  })
}

export function countdownDays(item: Pick<TripListItem, 'departureDate'>, today: string): number | null {
  if (!item.departureDate) return null
  const start = Date.parse(item.departureDate)
  const current = Date.parse(today)
  if (Number.isNaN(start) || Number.isNaN(current)) return null
  const days = Math.round((start - current) / 86400000)
  return days < 0 ? null : days
}

export function bannerTrip(
  items: TripDisplayItem[],
  options: TripQuery,
): {item: TripDisplayItem; days: number | null} | null {
  if (options.query.length > 0 || options.sort !== 0) return null
  const filtered = filterTrips(items, options)
  const next = filtered.filter(item => {
    const state = tripStatus(item, options.today)
    return state === 4 || (state === 2 && countdownDays(item, options.today) !== null)
  }).at(-1)
  if (!next) return null
  return {item: next, days: countdownDays(next, options.today)}
}

export function formatDateRange(
  item: Pick<TripListItem, 'departureDate' | 'endDate' | 'segmentCount'>,
): string {
  if (!item.departureDate) return '日期待定'
  const first = item.departureDate.replaceAll('-', '.')
  if (item.segmentCount > 1 && item.endDate) {
    return `${first} – ${item.endDate.slice(5).replace('-', '.')}`
  }
  return first
}

export function tripPhotoCity(item: Pick<TripListItem, 'cities' | 'originCity'>): string {
  return item.cities.find(city => city !== item.originCity) ?? item.cities[0] ?? ''
}

export function todayLabel(today: string): string {
  return today.replaceAll('-', '.')
}

export function emptyCopy(hasAnyItems: boolean): {title: string; body: string; action: string} {
  if (hasAnyItems) {
    return {
      title: '没有匹配的行程',
      body: '换个城市名，或清除筛选条件。',
      action: '清除筛选',
    }
  }
  return {
    title: '下一站，想去哪里？',
    body: '与 RailMind 聊聊你的出行计划，保存后就能在这里继续。',
    action: '开始规划',
  }
}

export function formatMinutes(minutes: number | null): string {
  if (minutes === null) return '待核实'
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60)
    const rest = minutes % 60
    return `${hours}小时${rest ? `${rest}分` : ''}`
  }
  return `${minutes}分`
}

export function stayMinutes(previousArrivalAt: string, nextDepartureAt: string): number | null {
  const previous = Date.parse(previousArrivalAt)
  const next = Date.parse(nextDepartureAt)
  if (Number.isNaN(previous) || Number.isNaN(next) || next < previous) return null
  return Math.round((next - previous) / 60000)
}

export type CompareSegmentMetric = {
  position: number
  departureDate: string
  destinationCity: string
  trains: string[]
}

export type CompareMetrics = {
  id: string
  title: string
  totalText: string
  perPersonText: string
  durationText: string
  seatLabel: string
  passengerCount: number
  segments: CompareSegmentMetric[]
}

export function buildCompareMetrics(detail: TripDetail): CompareMetrics {
  const {canvas, plan} = detail
  const totalText = canvas.totalPriceFen === null ? '待核实' : formatYuan(canvas.totalPriceFen)
  let perPersonText = '待核实'
  if (canvas.perPassengerFen !== null) {
    perPersonText = formatYuan(canvas.perPassengerFen)
  } else if (canvas.totalPriceFen !== null && plan.passengers.length > 0) {
    perPersonText = formatYuan(Math.round(canvas.totalPriceFen / plan.passengers.length))
  }
  const ordered = [...canvas.segments].sort((a, b) => a.position - b.position)
  let seatLabel = '席别待定'
  for (const segment of ordered) {
    const leg = [...segment.legs].sort((a, b) => a.position - b.position)[0]
    if (leg) {
      seatLabel = leg.seatTypeName
      break
    }
  }
  return {
    id: plan.id,
    title: plan.title,
    totalText,
    perPersonText,
    durationText: formatMinutes(canvas.totalTravelMinutes),
    seatLabel,
    passengerCount: plan.passengers.length,
    segments: ordered.map(segment => ({
      position: segment.position,
      departureDate: segment.departureDate,
      destinationCity: segment.destination.city,
      trains: [...segment.legs]
        .sort((a, b) => a.position - b.position)
        .map(leg => leg.trainNumber),
    })),
  }
}

export function compareLine(segment: CompareSegmentMetric): string {
  const trains = segment.trains.length ? segment.trains.join(' / ') : '车次待定'
  return `${segment.departureDate.slice(5)}　到${segment.destinationCity} · ${trains}`
}

export type BudgetDisplay = {prefix: string; amountText: string}

export function budgetInfo(canvas: CanvasData): BudgetDisplay | null {
  const budget = canvas.hardBudget
  if (!budget) return null
  if (budget.scope === 'TRIP_PER_PERSON') {
    return {
      prefix: '总预算',
      amountText: formatYuan(budget.amountFen * Math.max(1, canvas.passengers.length)),
    }
  }
  if (budget.scope === 'TRIP_TOTAL') {
    return {prefix: '总预算', amountText: formatYuan(budget.amountFen)}
  }
  return {prefix: '预算', amountText: formatYuan(budget.amountFen)}
}

export function seatLabelOf(canvas: CanvasData): string {
  const ordered = [...canvas.segments].sort((a, b) => a.position - b.position)
  for (const segment of ordered) {
    const leg = [...segment.legs].sort((a, b) => a.position - b.position)[0]
    if (leg) return leg.seatTypeName
  }
  return '席别待定'
}
