// 正式画布编辑草稿：映射后端 changes，并仅做本地暂估/校验，不伪造服务器结果。
import {formatYuan, type CanvasData} from './canvas'

export type CanvasBudgetScope =
  | 'TRIP_TOTAL'
  | 'TRIP_PER_PERSON'
  | 'SEGMENT_TOTAL'
  | 'SEGMENT_PER_PERSON'
export type CanvasDraft = {
  passengerCount: number
  dates: string[]
  seatType: string
  budgetYuan: string
  budgetScope: CanvasBudgetScope
}

export const CANVAS_SEATS: [string, string][] = [
  ['SECOND_CLASS', '二等座'],
  ['FIRST_CLASS', '一等座'],
  ['BUSINESS_CLASS', '商务座'],
  ['SOFT_SLEEPER', '软卧'],
  ['HARD_SLEEPER', '硬卧'],
  ['HARD_SEAT', '硬座'],
  ['NO_SEAT', '无座'],
]

export function currentSeatType(canvas: CanvasData): string {
  for (const segment of canvas.segments) {
    if (segment.legs.length) return segment.legs[0].seatType
  }
  return 'SECOND_CLASS'
}

export function draftFromCanvas(canvas: CanvasData): CanvasDraft {
  const budget = canvas.hardBudget
  const scope: CanvasBudgetScope = budget?.scope ?? 'TRIP_TOTAL'
  let budgetYuan = ''
  if (budget) {
    budgetYuan =
      budget.amountFen % 100 === 0
        ? String(budget.amountFen / 100)
        : String(budget.amountFen / 100)
  }
  return {
    passengerCount: canvas.passengers.length,
    dates: [...canvas.segments]
      .sort((a, b) => a.position - b.position)
      .map(segment => segment.departureDate),
    seatType: currentSeatType(canvas),
    budgetYuan,
    budgetScope: scope,
  }
}

export function validateCanvasDraft(canvas: CanvasData, draft: CanvasDraft): string {
  if (
    !Number.isInteger(draft.passengerCount) ||
    draft.passengerCount < 1 ||
    draft.passengerCount > 5
  ) {
    return '乘车人数必须为 1～5 人'
  }
  if (draft.dates.length !== canvas.segments.length) return '日期数量与行程段不一致'
  if (draft.dates.some(date => !/^\d{4}-\d{2}-\d{2}$/.test(date))) {
    return '请检查出发日期'
  }
  if (!draft.seatType) return '请选择席别'
  if (draft.budgetYuan.trim() !== '') {
    const amount = Number(draft.budgetYuan)
    if (!Number.isFinite(amount) || amount < 0) return '预算必须为非负金额'
  }
  return ''
}

export function buildCanvasChanges(
  canvas: CanvasData,
  draft: CanvasDraft,
  title?: string,
): Record<string, unknown> {
  const changes: Record<string, unknown> = {}
  if (title !== undefined && title.trim() && title.trim() !== canvas.title) {
    changes.title = title.trim()
  }
  if (draft.passengerCount !== canvas.passengers.length) {
    changes.passenger_count = draft.passengerCount
  }
  if (draft.seatType !== currentSeatType(canvas)) {
    changes.seat_type = draft.seatType
  }
  const currentDates = [...canvas.segments]
    .sort((a, b) => a.position - b.position)
    .map(segment => segment.departureDate)
  if (
    draft.dates.length === currentDates.length &&
    draft.dates.some((date, index) => date !== currentDates[index])
  ) {
    changes.dates = [...draft.dates]
  }
  const trimmedBudget = draft.budgetYuan.trim()
  if (trimmedBudget === '') {
    if (canvas.hardBudget !== null) changes.budget = null
  } else {
    const amountFen = Math.round(Number(trimmedBudget) * 100)
    const budget = canvas.hardBudget
    if (
      !budget ||
      budget.amountFen !== amountFen ||
      budget.scope !== draft.budgetScope
    ) {
      const change: Record<string, unknown> = {
        amount_fen: amountFen,
        scope: draft.budgetScope,
      }
      if (
        (draft.budgetScope === 'SEGMENT_TOTAL' ||
          draft.budgetScope === 'SEGMENT_PER_PERSON') &&
        budget?.segmentPosition !== null &&
        budget?.segmentPosition !== undefined
      ) {
        change.segment_position = budget.segmentPosition
      }
      changes.budget = change
    }
  }
  return changes
}

export type CanvasEstimate = {
  totalFen: number | null
  budgetDifferenceFen: number | null
  text: string
}

export function estimateCanvasDraft(canvas: CanvasData, draft: CanvasDraft): CanvasEstimate {
  const invalid = validateCanvasDraft(canvas, draft)
  if (invalid) return {totalFen: null, budgetDifferenceFen: null, text: invalid}
  const currentDates = [...canvas.segments]
    .sort((a, b) => a.position - b.position)
    .map(segment => segment.departureDate)
  const structural =
    draft.seatType !== currentSeatType(canvas) ||
    draft.dates.some((date, index) => date !== currentDates[index])
  let totalFen: number | null = null
  if (!structural) {
    if (canvas.perPassengerFen !== null) {
      totalFen = canvas.perPassengerFen * draft.passengerCount
    } else {
      totalFen = canvas.totalPriceFen
    }
  }
  let budgetDifferenceFen: number | null = null
  const trimmedBudget = draft.budgetYuan.trim()
  if (
    trimmedBudget !== '' &&
    totalFen !== null &&
    (draft.budgetScope === 'TRIP_TOTAL' || draft.budgetScope === 'TRIP_PER_PERSON')
  ) {
    const amountFen = Math.round(Number(trimmedBudget) * 100)
    const limitFen =
      draft.budgetScope === 'TRIP_PER_PERSON'
        ? amountFen * draft.passengerCount
        : amountFen
    budgetDifferenceFen = limitFen - totalFen
  }
  if (totalFen === null) {
    return {
      totalFen,
      budgetDifferenceFen,
      text: '暂估：席别或日期变化需提交后重新查询受影响段',
    }
  }
  let text = `暂估 ${formatYuan(totalFen)}（人均 ${formatYuan(Math.round(totalFen / draft.passengerCount))}）`
  if (budgetDifferenceFen !== null) {
    text +=
      budgetDifferenceFen < 0
        ? `　超出 ${formatYuan(-budgetDifferenceFen)}`
        : `　剩余 ${formatYuan(budgetDifferenceFen)}`
  }
  return {totalFen, budgetDifferenceFen, text}
}
