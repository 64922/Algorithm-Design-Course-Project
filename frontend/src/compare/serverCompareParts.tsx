import {Fragment, type ReactNode} from 'react'
import {Clock3, Star, TrainFront, Wallet} from 'lucide-react'
import {
  formatYuan, type CanvasComparison, type CanvasData, type ComparisonLeg,
  type ComparisonOption, type RecommendationTag,
} from '../services/canvas'
import {dayDiff, durationMinutes, localClock, minutesBetween} from './serverCompareModel'

export const TAG_TONE: Record<RecommendationTag, number> = {
  COMPREHENSIVE: 0, ECONOMY: 1, CHEAPEST: 1, TIME: 2, FASTEST: 2, COMFORT: 3, ALTERNATIVE: 3,
}
const TAG_LABEL: Record<RecommendationTag, string> = {
  COMPREHENSIVE: '综合推荐', ECONOMY: '经济优先', CHEAPEST: '最低价', TIME: '时间优先',
  FASTEST: '最快', COMFORT: '舒适优先', ALTERNATIVE: '备选方案',
}
const TAG_ICON = [Star, Wallet, Clock3, TrainFront]
const PROFILE_LABEL: Record<string, string> = {
  COMPREHENSIVE: '综合推荐', ECONOMY: '经济优先', TIME: '时间优先', COMFORT: '舒适优先',
}
const DIMENSION_LABEL: Record<string, string> = {
  PRICE: '总价', DURATION: '总耗时', TIME_MATCH: '时间匹配',
  TRANSFER_CONVENIENCE: '换乘便利', TRAIN_SEAT_MATCH: '车型与席别',
}

export function profileLabel(profile: string): string {
  return PROFILE_LABEL[profile] ?? profile
}

export function toneOf(option: ComparisonOption): number {
  return option.tags.length ? TAG_TONE[option.tags[0]] : 3
}

function remainingText(leg: ComparisonLeg): string {
  if (leg.availability === 'UNKNOWN' || leg.remaining === null) return '余票未知'
  if (leg.availability === 'NOT_OFFERED') return '不提供该席别'
  if (leg.availability === 'INSUFFICIENT') return '余票不足'
  return `余 ${leg.remaining} 张`
}

export function Bar({value}: {value: number}) {
  const safe = Math.max(0, Math.min(100, value))
  return <svg className="cpBar" width="100%" height="5" aria-hidden>
    <rect width="100%" height="5" rx="2.5" fill="#eaf0f7"/>
    <rect width={safe + '%'} height="5" rx="2.5" fill="currentColor"/>
  </svg>
}

export function OptionTitle({option, index}: {option: ComparisonOption; index: number}) {
  const tags: RecommendationTag[] = option.tags.length ? option.tags : ['ALTERNATIVE']
  return <div className="cpTitle"><strong>0{index + 1}</strong>
    {tags.map(tag => {
      const Icon = TAG_ICON[TAG_TONE[tag]]
      return <b key={tag} data-tone={TAG_TONE[tag]}><Icon/>{TAG_LABEL[tag]}</b>
    })}
  </div>
}

export function OptionPrice({
  option, budgetLimit, maxTotal,
}: {option: ComparisonOption; budgetLimit: number | null; maxTotal: number}) {
  const total = option.totalPriceFen
  const denominator = budgetLimit ?? maxTotal
  const barValue = total !== null && denominator > 0 ? 100 * total / denominator : 0
  const perPassenger = option.perPassengerTotalFen
  return <div className="cpPrice">
    <div className="cpLine">
      <strong data-best={option.tags.includes('CHEAPEST')}>
        {total === null ? '待核实' : formatYuan(total)}
      </strong>
      <span>人均 {perPassenger === null ? '待核实' : formatYuan(perPassenger)}</span>
    </div>
    <Bar value={barValue}/>
    {budgetLimit !== null && total !== null && <small>
      {budgetLimit - total >= 0
        ? `预算剩余 ${formatYuan(budgetLimit - total)}`
        : `超出预算 ${formatYuan(total - budgetLimit)}`}
      {budgetLimit > 0 ? ` · 已用 ${Math.round(100 * total / budgetLimit)}%` : ''}
    </small>}
  </div>
}

export function OptionTime({option}: {option: ComparisonOption}) {
  const minutes = option.totalTravelMinutes
  return <div className="cpLine cpDuration">
    <strong data-best={option.tags.includes('FASTEST')}>
      {minutes === null ? '待核实' : durationMinutes(minutes)}
    </strong>
    <span>{option.transferCount ? `换乘 ${option.transferCount} 次` : '全程直达'}</span>
  </div>
}

export function OptionAction({
  option, disabled, onAdopt,
}: {option: ComparisonOption; disabled: boolean; onAdopt: () => void}) {
  return <>
    <button className="cpUse" disabled={disabled}
      title={option.unavailableReason ?? undefined}
      onClick={onAdopt}>采用此方案</button>
    {!option.adoptable && option.unavailableReason
      && <small style={{display: 'block', marginTop: 6, color: 'var(--muted)'}}>
        {option.unavailableReason}
      </small>}
  </>
}

export function OptionScore({
  option, profile,
}: {option: ComparisonOption; profile: CanvasComparison['profile'] | undefined}) {
  const breakdown = option.scoreBreakdowns.find(item => item.profile === profile)
    ?? option.scoreBreakdowns[0]
  const dimensions = breakdown?.dimensions ?? []
  return <div className="cpScore">
    <div className="cpLine"><b>综合得分</b><strong>{option.comprehensiveScore.toFixed(1)} / 100</strong></div>
    {dimensions.map(dimension => <div className="cpDim" key={dimension.dimension}>
      <span>{DIMENSION_LABEL[dimension.dimension] ?? dimension.dimension}</span>
      <Bar value={dimension.utility * 100}/>
      {dimension.weightedPoints.toFixed(1)} / {dimension.weightPercent}
    </div>)}
  </div>
}

export function TimeBand({
  option, rows, orderedSegments, segmentIndex,
}: {
  option: ComparisonOption
  rows: ComparisonOption[]
  orderedSegments: CanvasData['segments']
  segmentIndex: number
}): ReactNode {
  const planSegment = orderedSegments[segmentIndex]
  const optionLegs = rows.map(item => {
    const segment = item.segments.find(entry => entry.position === planSegment.position)
    return segment ? [...segment.legs].sort((a, b) => a.position - b.position) : []
  })
  const starts = optionLegs.flatMap(legs => legs.length ? [Date.parse(legs[0].departureAt)] : [])
  const ends = optionLegs.flatMap(legs => legs.length
    ? [Date.parse(legs[legs.length - 1].arrivalAt)] : [])
  if (!starts.length || !ends.length) return null
  const start = Math.min(...starts)
  const end = Math.max(...ends)
  const x = (value: number) => end === start ? '50%' : 3 + 94 * (value - start) / (end - start) + '%'
  const currentSegment = option.segments.find(entry => entry.position === planSegment.position)
  const legs = currentSegment
    ? [...currentSegment.legs].sort((a, b) => a.position - b.position) : []
  if (!legs.length) return null
  const first = legs[0]
  const last = legs[legs.length - 1]
  const crossDays = Math.max(0, dayDiff(first.departureAt, last.arrivalAt))
  return <>
    <div className="cpLine cpTime">
      <b>{localClock(first.departureAt)}</b>
      <span>{durationMinutes(minutesBetween(first.departureAt, last.arrivalAt))}</span>
      <b>{localClock(last.arrivalAt)}{crossDays > 0 && <sup>+{crossDays}</sup>}</b>
    </div>
    <svg width="100%" height="16"
      aria-label={'本段时间轴 ' + localClock(new Date(start).toISOString()) + ' 至 '
        + localClock(new Date(end).toISOString())}
      role="img">
      <path d="M0 8H10000" stroke="#dfe6f0" strokeWidth="2"/>
      {legs.map((leg, index) => {
        const rideStart = Date.parse(leg.departureAt)
        const rideEnd = Date.parse(leg.arrivalAt)
        const previousEnd = index > 0 ? Date.parse(legs[index - 1].arrivalAt) : rideStart
        return <Fragment key={leg.candidateId + index}>
          {index > 0 && <line x1={x(previousEnd)} x2={x(rideStart)} y1="8" y2="8"
            stroke="currentColor" strokeDasharray="2 3" strokeWidth="2"/>}
          <line x1={x(rideStart)} x2={x(rideEnd)} y1="8" y2="8"
            stroke="currentColor" strokeWidth="4"/>
          {[rideStart, rideEnd].map(moment => <circle key={moment} cx={x(moment)} cy="8"
            r="3" stroke="currentColor" strokeWidth="2" fill="white"/>)}
        </Fragment>
      })}
    </svg>
    <div className="cpLine"><span>{first.originStation.name}</span><span>{last.destinationStation.name}</span></div>
    {legs.map((leg, index) => <Fragment key={leg.candidateId + index}>
      {index > 0 && <div>
        {leg.originStation.name} {localClock(legs[index - 1].arrivalAt)}–{localClock(leg.departureAt)}
        {' · '}等 {minutesBetween(legs[index - 1].arrivalAt, leg.departureAt)} 分
      </div>}
      <div className="cpLine cpStock">
        <strong>{leg.trainNumber}</strong> {leg.seatTypeName} · {remainingText(leg)}
        <span>{leg.priceFen === null ? '票价未知' : formatYuan(leg.priceFen) + '/人'}</span>
      </div>
    </Fragment>)}
  </>
}

export function SegmentCaption({
  orderedSegments, segmentIndex, segmentCount, cities,
}: {
  orderedSegments: CanvasData['segments']
  segmentIndex: number
  segmentCount: number
  cities: string[]
}) {
  const planSegment = orderedSegments[segmentIndex]
  const name = segmentCount === 2 ? (segmentIndex ? '返程' : '去程') : `第 ${segmentIndex + 1} 段`
  const date = planSegment
    ? `${Number(planSegment.departureDate.slice(5, 7))}月${Number(planSegment.departureDate.slice(8, 10))}日`
    : ''
  return <div className="cpCaption">
    <b>{name}　{planSegment?.origin.city ?? cities[segmentIndex]} → {planSegment?.destination.city ?? cities[segmentIndex + 1]}</b>
    {date}
  </div>
}
