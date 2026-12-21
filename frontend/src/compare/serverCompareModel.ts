import {formatYuan, type CanvasComparison, type CanvasData, type ComparisonOption} from '../services/canvas'

const dateFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const timeFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false,
})

export function localDate(iso: string): string {
  return dateFmt.format(new Date(iso))
}
export function localClock(iso: string): string {
  return timeFmt.format(new Date(iso))
}
export function dayDiff(fromIso: string, toIso: string): number {
  return Math.round((Date.parse(localDate(toIso)) - Date.parse(localDate(fromIso))) / 86400000)
}
export function minutesBetween(fromIso: string, toIso: string): number {
  return Math.round((Date.parse(toIso) - Date.parse(fromIso)) / 60000)
}
export function durationMinutes(minutes: number): string {
  const hours = Math.floor(minutes / 60)
  const rest = Math.abs(minutes % 60)
  return (hours ? `${hours}小时` : '') + (rest ? `${rest}分` : hours ? '' : '0分')
}

export function displayBudgetLimit(canvas: CanvasData): number | null {
  const budget = canvas.hardBudget
  if (!budget) return null
  if (budget.scope === 'TRIP_TOTAL') return budget.amountFen
  if (budget.scope === 'TRIP_PER_PERSON') {
    return budget.amountFen * Math.max(1, canvas.passengers.length)
  }
  return budget.amountFen
}

export type BudgetCheck = {limitFen: number | null; actualFen: number | null; leftFen: number | null}

function segmentBudgetCheck(
  canvas: CanvasData,
  totalFen: number,
  segmentCosts: {position: number; totalFen: number; perPersonFen: number}[],
): BudgetCheck {
  const budget = canvas.hardBudget
  if (!budget) return {limitFen: null, actualFen: null, leftFen: null}
  const passengers = Math.max(1, canvas.passengers.length)
  if (budget.scope === 'TRIP_TOTAL') {
    return {limitFen: budget.amountFen, actualFen: totalFen, leftFen: budget.amountFen - totalFen}
  }
  if (budget.scope === 'TRIP_PER_PERSON') {
    const limit = budget.amountFen * passengers
    return {limitFen: limit, actualFen: totalFen, leftFen: limit - totalFen}
  }
  const target = segmentCosts.find(item => item.position === (budget.segmentPosition ?? 1))
  if (!target) return {limitFen: null, actualFen: null, leftFen: null}
  if (budget.scope === 'SEGMENT_TOTAL') {
    return {limitFen: budget.amountFen, actualFen: target.totalFen, leftFen: budget.amountFen - target.totalFen}
  }
  const limit = budget.amountFen * passengers
  return {limitFen: limit, actualFen: target.totalFen, leftFen: limit - target.totalFen}
}

export type ComboSegmentChoice = {
  optionIndex: number
  optionId: string
  segment: ComparisonOption['segments'][number]
}
export type ComboMeasure = {
  mix: number[]
  segments: ComboSegmentChoice[]
  totalFen: number | null
  perPassengerFen: number | null
  minutes: number
  transfers: number
  limitFen: number | null
  leftFen: number | null
  invalid: string
  problem: string
}

function chooseSegment(option: ComparisonOption, position: number) {
  return option.segments.find(item => item.position === position) ?? null
}

export function measureCombination(
  canvas: CanvasData,
  comparison: CanvasComparison,
  mix: number[],
): ComboMeasure | null {
  const orderedSegments = [...canvas.segments].sort((a, b) => a.position - b.position)
  if (mix.length !== orderedSegments.length) return null
  if (mix.some(index => !comparison.options[index])) return null
  const passengers = Math.max(1, canvas.passengers.length)
  const chosen: ComboSegmentChoice[] = []
  const segmentCosts: {position: number; totalFen: number; perPersonFen: number}[] = []
  let invalid = ''
  let minutes = 0
  let transfers = 0
  let perPassengerFen: number | null = 0
  let totalFen: number | null = 0
  let previousArrival: string | null = null
  let previousMinStay: number | null = null
  for (let index = 0; index < orderedSegments.length; index++) {
    const planSegment = orderedSegments[index]
    const optionIndex = mix[index]
    const option = comparison.options[optionIndex]
    const segment = chooseSegment(option, planSegment.position)
    if (!segment || segment.legs.length === 0) return null
    chosen.push({optionIndex, optionId: option.optionId, segment})
    const legs = [...segment.legs].sort((a, b) => a.position - b.position)
    const first = legs[0]
    const last = legs[legs.length - 1]
    if (localDate(first.departureAt) !== planSegment.departureDate) {
      invalid = invalid || '日期与当前计划不一致'
    }
    let segmentPerPerson = 0
    let priceKnown = true
    for (const leg of legs) {
      if (leg.priceFen === null) {
        priceKnown = false
        invalid = invalid || '票价待核实'
      } else {
        segmentPerPerson += leg.priceFen
      }
      if (leg.availability === 'NOT_OFFERED') invalid = invalid || '该席别不可售'
      else if (leg.availability === 'UNKNOWN' || leg.availability === 'AVAILABLE' && leg.remaining === null) {
        invalid = invalid || '余票待核实'
      } else if (leg.availability === 'INSUFFICIENT' || (leg.remaining !== null && leg.remaining < passengers)) {
        invalid = invalid || '余票不足'
      }
    }
    if (legs.length === 2) {
      transfers += 1
      if (first.destinationStation.stationCode !== legs[1].originStation.stationCode) {
        invalid = invalid || '换乘站不一致'
      }
      const wait = minutesBetween(first.arrivalAt, legs[1].departureAt)
      if (wait < 30) invalid = invalid || '换乘不足 30 分钟'
      else if (wait > 180) invalid = invalid || '换乘超过 180 分钟'
    }
    minutes += Math.max(0, minutesBetween(first.departureAt, last.arrivalAt))
    if (previousArrival !== null) {
      const gap = minutesBetween(previousArrival, first.departureAt)
      if (gap < 0) invalid = invalid || '下一段出发早于上一段抵达'
      else if (previousMinStay !== null && gap < previousMinStay) {
        invalid = invalid || `主动停留不足 ${previousMinStay} 分钟`
      }
    }
    previousArrival = last.arrivalAt
    const rawMinStay = planSegment.constraints.min_stay_minutes
    previousMinStay = typeof rawMinStay === 'number' && Number.isFinite(rawMinStay) ? rawMinStay : null
    if (!priceKnown) {
      perPassengerFen = null
      totalFen = null
      segmentCosts.push({position: planSegment.position, totalFen: 0, perPersonFen: 0})
    } else {
      const segmentTotal = segmentPerPerson * passengers
      if (perPassengerFen !== null) perPassengerFen += segmentPerPerson
      if (totalFen !== null) totalFen += segmentTotal
      segmentCosts.push({
        position: planSegment.position, totalFen: segmentTotal, perPersonFen: segmentPerPerson,
      })
    }
  }
  const budget = totalFen === null
    ? {limitFen: null, actualFen: null, leftFen: null}
    : segmentBudgetCheck(canvas, totalFen, segmentCosts)
  let problem = invalid
  if (!problem && budget.leftFen !== null && budget.leftFen < 0) {
    problem = `超出预算 ${formatYuan(-budget.leftFen)}`
  }
  return {
    mix: [...mix],
    segments: chosen,
    totalFen,
    perPassengerFen,
    minutes,
    transfers,
    limitFen: budget.limitFen,
    leftFen: budget.leftFen,
    invalid,
    problem,
  }
}

const TOKEN_RE = /第\s*([一二三四1234])\s*(?:套|个|项|种|方案)?|最便宜|便宜|经济优先|经济|最快|时间优先|时间|舒适优先|舒适|综合推荐|综合|备选方案|备选/g
const OUT_RE = /去程/
const RET_RE = /返程|回程|回来/
const ORDINAL: Record<string, number> = {一: 0, 二: 1, 三: 2, 四: 3, '1': 0, '2': 1, '3': 2, '4': 3}

export function optionIndexForToken(comparison: CanvasComparison, token: string): number | null {
  const ordinal = token.match(/^第\s*([一二三四1234])/)
  if (ordinal) {
    const index = ORDINAL[ordinal[1]]
    return comparison.options[index] ? index : null
  }
  const options = comparison.options
  const byTag = (...tags: string[]) => {
    for (const tag of tags) {
      const index = options.findIndex(option => option.tags.includes(tag as never))
      if (index >= 0) return index
    }
    return -1
  }
  const uniqueMin = (key: 'totalPriceFen' | 'totalTravelMinutes') => {
    const values = options
      .map((option, index) => ({index, value: option[key]}))
      .filter(item => item.value !== null) as {index: number; value: number}[]
    if (!values.length) return null
    const min = Math.min(...values.map(item => item.value))
    const winners = values.filter(item => item.value === min)
    return winners.length === 1 ? winners[0].index : null
  }
  const uniqueScore = (profile: string) => {
    const scored = options
      .map((option, index) => {
        const breakdown = option.scoreBreakdowns.find(item => item.profile === profile)
        return breakdown ? {index, score: breakdown.totalScore} : null
      })
      .filter((item): item is {index: number; score: number} => item !== null)
    if (!scored.length) return null
    const max = Math.max(...scored.map(item => item.score))
    const winners = scored.filter(item => item.score === max)
    return winners.length === 1 ? winners[0].index : null
  }
  if (token === '最便宜' || token === '便宜') {
    const tagIndex = byTag('CHEAPEST')
    return tagIndex >= 0 ? tagIndex : uniqueMin('totalPriceFen')
  }
  if (token === '最快') {
    const tagIndex = byTag('FASTEST')
    return tagIndex >= 0 ? tagIndex : uniqueMin('totalTravelMinutes')
  }
  if (token === '综合推荐' || token === '综合') {
    const tagIndex = byTag('COMPREHENSIVE')
    return tagIndex >= 0 ? tagIndex : options.length ? 0 : null
  }
  if (token === '经济优先' || token === '经济') {
    const tagIndex = byTag('ECONOMY', 'CHEAPEST')
    return tagIndex >= 0 ? tagIndex : uniqueScore('ECONOMY')
  }
  if (token === '时间优先' || token === '时间') {
    const tagIndex = byTag('TIME', 'FASTEST')
    return tagIndex >= 0 ? tagIndex : uniqueScore('TIME')
  }
  if (token === '舒适优先' || token === '舒适') {
    const tagIndex = byTag('COMFORT')
    return tagIndex >= 0 ? tagIndex : uniqueScore('COMFORT')
  }
  if (token === '备选方案' || token === '备选') {
    const tagIndex = byTag('ALTERNATIVE')
    return tagIndex >= 0 ? tagIndex : null
  }
  return null
}

export type ParsedSelection =
  | {kind: 'single'; index: number}
  | {kind: 'combo'; outbound: number; ret: number}
  | {kind: 'ambiguous'; message: string}

export function parseSelectionText(
  text: string,
  comparison: CanvasComparison,
  segmentCount: number,
): ParsedSelection | null {
  const outMatch = OUT_RE.exec(text)
  const retMatch = RET_RE.exec(text)
  const tokens = [...text.matchAll(TOKEN_RE)].map(match => ({
    start: match.index ?? 0,
    token: match[0].trim(),
  }))
  if (outMatch || retMatch) {
    if (!outMatch || !retMatch) {
      return {kind: 'ambiguous', message: '请说明去程和返程分别采用第几套。'}
    }
    if (segmentCount !== 2) {
      return {kind: 'ambiguous', message: '当前行程不是两段往返，无法按去程/返程组合。'}
    }
    const keywords = [
      {pos: outMatch.index, len: outMatch[0].length, kind: 'OUT'},
      {pos: retMatch.index, len: retMatch[0].length, kind: 'RET'},
    ].sort((a, b) => a.pos - b.pos)
    const filler = /^[\s，,。；;、:：的这那方案个项种套采用选择选用就要就用就第用选]*$/
    const assigned: Record<string, string> = {}
    for (const item of tokens) {
      const tokenEnd = item.start + item.token.length
      const preceding = keywords
        .filter(keyword => keyword.pos + keyword.len <= item.start)
        .sort((a, b) => b.pos - a.pos)[0]
      const following = keywords
        .filter(keyword => keyword.pos >= tokenEnd)
        .sort((a, b) => a.pos - b.pos)[0]
      let kind: string
      if (preceding && filler.test(text.slice(preceding.pos + preceding.len, item.start))) {
        kind = preceding.kind
      } else if (following && filler.test(text.slice(tokenEnd, following.pos))) {
        kind = following.kind
      } else {
        const ranked = keywords
          .map(keyword => ({
            distance: Math.abs(item.start - keyword.pos),
            following: keyword.pos > item.start ? 0 : 1,
            kind: keyword.kind,
          }))
          .sort((a, b) => a.distance - b.distance || a.following - b.following)
        if (ranked.length === 2 && ranked[0].distance === ranked[1].distance
          && ranked[0].following === ranked[1].following) {
          return {kind: 'ambiguous', message: '请说明去程和返程分别采用第几套。'}
        }
        kind = ranked[0].kind
      }
      if (assigned[kind] && assigned[kind] !== item.token) {
        return {kind: 'ambiguous', message: '请说明去程和返程分别采用第几套。'}
      }
      assigned[kind] = item.token
    }
    if (!assigned.OUT || !assigned.RET) {
      return {kind: 'ambiguous', message: '请说明去程和返程分别采用第几套。'}
    }
    const outbound = optionIndexForToken(comparison, assigned.OUT)
    const ret = optionIndexForToken(comparison, assigned.RET)
    if (outbound === null || ret === null) {
      return {kind: 'ambiguous', message: `当前仅有 ${comparison.options.length} 套，请按画布中的编号选择。`}
    }
    return {kind: 'combo', outbound, ret}
  }
  if (!tokens.length) return null
  if (!/(?:采用|选择|选|就要|就用|就第|用第|我要|用|就)\s*(?:第|最便宜|便宜|最快|经济|时间|舒适|综合|备选)/.test(text)) {
    return null
  }
  const indices = new Set<number>()
  for (const item of tokens) {
    const index = optionIndexForToken(comparison, item.token)
    if (index === null) {
      return {kind: 'ambiguous', message: `当前仅有 ${comparison.options.length} 套，请按画布中的编号选择。`}
    }
    indices.add(index)
  }
  if (indices.size !== 1) {
    return {kind: 'ambiguous', message: '无法唯一确定方案，请按画布中的编号选择。'}
  }
  return {kind: 'single', index: [...indices][0]}
}
