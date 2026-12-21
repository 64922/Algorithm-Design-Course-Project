import {useState} from 'react'
import {ChevronDown,TrainFront} from 'lucide-react'
import {formatYuan, sourceLabel, type CanvasData, type CanvasLeg, type CanvasSegment} from '../services/canvas'
import {dateLabel, duration} from './model'
import {dayDiff, localClock} from './serverTime'
import './planner.css'

function availabilityText(leg: CanvasLeg) {
  if (leg.availability === 'UNKNOWN') return '余票未知'
  if (leg.availability === 'INSUFFICIENT' || leg.availability === 'NOT_OFFERED') {
    return leg.availability === 'NOT_OFFERED' ? '不提供该席别' : '余票不足'
  }
  if (leg.remaining === null) return '余票未知'
  return `余票 ${leg.remaining} 张`
}

export function LegTicket({leg, canvas}: {leg: CanvasLeg; canvas: CanvasData}) {
  const [open, expand] = useState(false)
  const stops = leg.stops
  const middle = stops === null ? null : stops.slice(1, -1)
  const crossDays = Math.max(0, dayDiff(leg.departureAt, leg.arrivalAt))
  const departure = localClock(leg.departureAt)
  const arrival = localClock(leg.arrivalAt)
  return <section className="stubRail">
    <div className="prRow">
      <strong><TrainFront/>　{leg.trainNumber}</strong>
      <span>{leg.seatTypeName} × {canvas.passengers.length}　<em className="prSource">{sourceLabel(leg.source)}</em></span>
    </div>
    <div className="prTimes">
      <div><b>{departure}</b>{leg.originStation.name}</div>
      <button aria-expanded={open} aria-label={leg.trainNumber + '经停站'} onClick={() => expand(!open)}>
        {duration(leg.durationMinutes)}
        <svg viewBox="0 0 180 14" aria-hidden="true">
          <path d="M6 7H174" stroke="currentColor" strokeWidth="2"/>
          {[6,174].map(x => <circle key={x} cx={x} cy="7" r="5" fill="white" stroke="currentColor" strokeWidth="3"/>)}
          {middle !== null && middle.map((s, i) => <circle key={i} cx={6 + (i + 1) * 168 / (middle.length + 1)} cy="7" r="3" fill="currentColor"/>)}
        </svg>
        <span>{stops === null ? '经停信息不可用' : `经停 ${middle?.length ?? 0} 站`} <ChevronDown/></span>
      </button>
      <div><b>{arrival}{crossDays > 0 && <sup>+{crossDays} 天</sup>}</b>{leg.destinationStation.name}</div>
    </div>
    {open && <div className="prStops">
      {stops === null
        ? <div>经停信息不可用 <span>未获得该车次经停数据</span></div>
        : (middle && middle.length > 0
          ? middle.map((stop, index) => <div key={index}>
            {stop.stationName}
            <span>
              {stop.dayOffset > 0 ? `第 ${stop.dayOffset + 1} 天 ` : ''}
              {stop.arrivalAt ? `${localClock(stop.arrivalAt)} 到` : '到达时刻未知'}
              {stop.departureAt ? ` · ${localClock(stop.departureAt)} 开` : ' · 出发时刻未知'}
            </span>
          </div>)
          : <div>暂无中间经停站 <span>该车次未提供中间站</span></div>)}
    </div>}
    <div className="prFoot">
      <span>{availabilityText(leg)} · {leg.availability}</span>
      {leg.priceFen === null
        ? <span>票价未知 <b>待核实</b></span>
        : <span>{formatYuan(leg.priceFen)} / 人 <b>{formatYuan(leg.priceFen * canvas.passengers.length)}</b></span>}
    </div>
  </section>
}

export function SegmentBlock({segment, canvas}: {segment: CanvasSegment; canvas: CanvasData}) {
  const [fold, setFold] = useState(false)
  const segmentName = canvas.tripType === 'ROUND_TRIP'
    ? (segment.position % 2 === 0 ? '返程' : '去程')
    : `第 ${segment.position} 段`
  const sortedLegs = [...segment.legs].sort((a, b) => a.position - b.position)
  const hasTransfer = sortedLegs.length > 1
  return <div className="prSegment">
    <button className="prTitle" aria-expanded={!fold} onClick={() => setFold(!fold)}>
      <i/>{segmentName}<span>{dateLabel(segment.departureDate)}</span>
      <span className="grow"/>{fold ? (segment.costFen === null ? '待核实' : formatYuan(segment.costFen)) : hasTransfer ? '同站换乘' : '直达'}<ChevronDown/>
    </button>
    {!fold && sortedLegs.map((leg, index) => {
      const previous = index > 0 ? sortedLegs[index - 1] : null
      const waitMinutes = previous
        ? Math.max(0, Math.round((Date.parse(leg.departureAt) - Date.parse(previous.arrivalAt)) / 60000))
        : 0
      return <div key={leg.position}>
        {index > 0 && <div className="prLink">
          {leg.originStation.name} · 同站换乘　{waitMinutes} 分钟
        </div>}
        <LegTicket leg={leg} canvas={canvas}/>
      </div>
    })}
    {!fold && segment.legs.length === 0 && <div className="prStay">该行程段暂无已选车次，可重新规划或调整条件</div>}
  </div>
}
