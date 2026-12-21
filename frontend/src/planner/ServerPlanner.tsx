import {useState} from 'react'
import {Bookmark,CalendarDays,ChevronDown,Columns2,Ellipsis,SlidersHorizontal,TrainFront,Users,X} from 'lucide-react'
import {CityPhoto} from '../Cities'
import {formatYuan, sourceLabel, type CanvasData, type CanvasLeg, type CanvasSegment} from '../services/canvas'
import {dateLabel, duration} from './model'
import {ServerEditor} from './Editor'
import './planner.css'

type Props = {
  canvas: CanvasData
  width: number
  resize: (value: number) => void
  tab: (mode: number) => void
  commitCanvas: (canvas: CanvasData) => void
  notice: (message: string) => void
}

const dateFmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const timeFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false,
})

function localDate(iso: string) {
  return dateFmt.format(new Date(iso))
}
function localClock(iso: string) {
  return timeFmt.format(new Date(iso))
}
function dayDiff(fromIso: string, toIso: string) {
  return Math.round((Date.parse(localDate(toIso)) - Date.parse(localDate(fromIso))) / 86400000)
}
function queryTime(iso: string) {
  return `${localDate(iso)} ${localClock(iso)}`
}
function availabilityText(leg: CanvasLeg) {
  if (leg.availability === 'UNKNOWN') return '余票未知'
  if (leg.availability === 'INSUFFICIENT' || leg.availability === 'NOT_OFFERED') {
    return leg.availability === 'NOT_OFFERED' ? '不提供该席别' : '余票不足'
  }
  if (leg.remaining === null) return '余票未知'
  return `余票 ${leg.remaining} 张`
}
function budgetLimitFen(canvas: CanvasData): number | null {
  const budget = canvas.hardBudget
  if (!budget) return null
  if (budget.scope === 'TRIP_TOTAL') return budget.amountFen
  if (budget.scope === 'TRIP_PER_PERSON') {
    return budget.amountFen * Math.max(1, canvas.passengers.length)
  }
  return budget.amountFen
}
function budgetLabel(canvas: CanvasData) {
  const budget = canvas.hardBudget
  if (!budget) return '不限预算'
  const scope =
    budget.scope === 'TRIP_PER_PERSON' || budget.scope === 'SEGMENT_PER_PERSON'
      ? '人均'
      : '预算'
  return `${scope} ${formatYuan(budget.amountFen)}`
}

function LegTicket({leg, canvas}: {leg: CanvasLeg; canvas: CanvasData}) {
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

function SegmentBlock({segment, canvas}: {segment: CanvasSegment; canvas: CanvasData}) {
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

export function ServerPlanner({canvas, width, resize, tab, commitCanvas, notice}: Props) {
  const [photo, pick] = useState(0)
  const [compact, shrink] = useState(false)
  const [editing, setEditor] = useState(false)
  const [more, menu] = useState(false)
  const segments = [...canvas.segments].sort((a, b) => a.position - b.position)
  const originCity = segments[0]?.origin.city ?? '出发地'
  const destinations = segments
    .map(segment => segment.destination.city)
    .filter(city => city && city !== originCity)
  const cities = destinations
  const total = canvas.totalPriceFen
  const difference = canvas.budgetDifferenceFen
  const over = difference !== null && difference < 0
  const limit = budgetLimitFen(canvas)
  const percent = limit === null || total === null || limit === 0
    ? 0
    : Math.round(total / limit * 1000) / 10
  const days = segments.length
    ? 1 + Math.max(0, dayDiff(segments[0].departureDate, segments[segments.length - 1].departureDate))
    : 1
  function copySummary() {
    const lines = segments.map(segment => {
      const trains = segment.legs.map(leg => `${leg.trainNumber} ${leg.originStation.name} ${localClock(leg.departureAt)} → ${leg.destinationStation.name} ${localClock(leg.arrivalAt)}`).join('，同站换乘 ')
      return `${dateLabel(segment.departureDate)}　${trains}`
    })
    const text = [canvas.title, `${canvas.passengers.map(p => p.displayName).join('、')}`, ...lines, `模拟合计 ${total === null ? '待核实' : formatYuan(total)}`].join('\n')
    void navigator.clipboard.writeText(text).then(() => notice('摘要已复制')).catch(() => notice('剪贴板不可用'))
    menu(false)
  }
  return <aside className={'planner' + (compact ? ' prSmall' : '')} style={{width: width + '%'}} aria-label="行程画布">
    <div className="grip" role="separator" aria-orientation="vertical" aria-label="调整画布宽度" tabIndex={0}
      aria-valuemin={42} aria-valuemax={61} aria-valuenow={Math.round(width)}
      onKeyDown={event => {if (event.key === 'ArrowRight') resize(width - 2); if (event.key === 'ArrowLeft') resize(width + 2)}}
      onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={event => {if (event.currentTarget.hasPointerCapture(event.pointerId)) resize((innerWidth - event.clientX) / (innerWidth - 72) * 100)}}/>
    <div className="prTop"><b>行程画布</b><span>{compact ? `${originCity} → ${cities.join(' → ')} · ${canvas.passengers.length} 人` : `${canvas.title} · 版本 ${canvas.revision}`}</span>
      <button aria-label="关闭画布" onClick={() => tab(0)}><X/></button>
    </div>
    <div className="prBody" onScroll={event => shrink(event.currentTarget.scrollTop > 108)}>
      <div className="prCover">
        <CityPhoto city={destinations[photo] ?? destinations[0] ?? originCity}/>
        <div className="prHeading"><small>RAILMIND　/　{canvas.tripType}</small>
          <h2>{originCity} {canvas.tripType === 'ROUND_TRIP' ? '⇄' : '→'} {destinations.join(' → ')}</h2>
          <p>{segments[0] ? dateLabel(segments[0].departureDate) : '日期待定'}　·　{days} 天　·　{canvas.passengers.length} 人　·　版本 {canvas.revision}</p>
        </div>
        {cities.length > 1 && <div className="prDest">{cities.map((city, index) => <button key={city + index} aria-pressed={photo === index} onClick={() => pick(index)}>{city}</button>)}</div>}
      </div>
      <div className="prFilters">
        <button onClick={() => setEditor(true)} title="调整日期"><CalendarDays/>{segments.map(segment => segment.departureDate.slice(5).replace('-', '/')).join(' – ')}</button>
        <button onClick={() => setEditor(true)} title={canvas.passengers.map(p => p.displayName).join('、')}><Users/>{canvas.passengers.length} 人</button>
        <button onClick={() => setEditor(true)}>{budgetLabel(canvas)}</button>
        <button onClick={() => setEditor(true)}>{segments[0]?.legs[0]?.seatTypeName ?? '席别待定'}</button>
        <button onClick={() => setEditor(true)} aria-label="编辑条件"><SlidersHorizontal/>版本 {canvas.revision}</button>
      </div>
      {over && difference !== null && <section className="prAlert">
        <b>当前方案超出预算 · 超出 {formatYuan(-difference)}</b>
        <p>{canvas.conflicts.find(item => item.code === 'HARD_BUDGET_EXCEEDED')?.message ?? '当前计划已保留，可调整预算或人数后重试。'}</p>
        <button onClick={() => setEditor(true)}>调整预算</button>
      </section>}
      {segments.map(segment => <SegmentBlock key={segment.position} segment={segment} canvas={canvas}/>)}
      <div className="prReasons">
        <b>{over ? '行程说明' : '计划状态与依据'}</b>
        <p>来源：{sourceLabel(canvas.source)}（{canvas.source}）　·　查询时间：{queryTime(canvas.queriedAt)}</p>
        {canvas.conflicts.map((item, index) => <p key={'c' + index}>冲突：{item.message}</p>)}
        {canvas.pending.map((item, index) => <p key={'p' + index}>待核实：{item.message}</p>)}
        {canvas.coverageGaps.map((item, index) => <p key={'g' + index}>覆盖说明：{item.message}</p>)}
        <p>已查范围：{canvas.coverageNote}</p>
        <details><summary>查看免责声明与计算依据 <ChevronDown/></summary>
          <p>{canvas.disclaimer}</p>
          <p>结果集：{canvas.resultSetId ?? '暂无'}　·　当前方案：{canvas.selectedOptionId ?? '暂无'}</p>
          <p>推荐方案数：{canvas.recommendedOptionIds.length}；候选组合由当前计划各段候选项组成，仅代表已查范围。</p>
        </details>
      </div>
      <section className="prCosts">
        <b>铁路费用</b>
        {segments.map(segment => <div key={segment.position}>
          {segment.origin.city} → {segment.destination.city}
          <span>{segment.costFen === null ? '待核实' : formatYuan(segment.costFen)}</span>
        </div>)}
        <div>人均 {canvas.perPassengerFen === null ? '待核实' : formatYuan(canvas.perPassengerFen)}<b>全程 {total === null ? '待核实' : formatYuan(total)}</b></div>
        {canvas.hardBudget !== null && limit !== null && <div className={'prBudget ' + (over ? 'over' : percent >= 90 ? 'near' : '')}>
          <div><i style={{width: Math.min(100, Math.max(0, percent)) + '%'}}/></div>
          <span>总预算 {formatYuan(limit)} {limit > 0 ? '· ' + percent + '%' : ''}</span>
          {difference !== null && <b>{over ? '超出' : '剩余'} {formatYuan(Math.abs(difference))}</b>}
        </div>}
      </section>
    </div>
    <div className="prDock">
      <div><small>全程参考价</small><b key={total ?? 'unknown'}>{total === null ? '待核实' : formatYuan(total)}</b></div>
      <button title="对比方案" onClick={() => notice('组合对比由后续票接入')}><Columns2/>对比方案</button>
      <button className="prPrimary" title="保存与交易由后续票接入" onClick={() => notice('保存与交易由后续票接入')}><Bookmark/>保存计划</button>
      <button title="更多操作" aria-expanded={more} onClick={() => menu(!more)}><Ellipsis/></button>
      {more && <div className="prMenu">
        <button onClick={copySummary}>复制行程摘要</button>
        <button onClick={() => {menu(false); notice('保存与交易由后续票接入')}}>保存与交易由后续票接入</button>
      </div>}
    </div>
    {editing && <ServerEditorEntry canvas={canvas} close={() => setEditor(false)} commitCanvas={commitCanvas} notice={notice}/>}
  </aside>
}

function ServerEditorEntry({canvas, close, commitCanvas, notice}: {
  canvas: CanvasData
  close: () => void
  commitCanvas: (canvas: CanvasData) => void
  notice: (message: string) => void
}) {
  return <ServerEditor canvas={canvas} close={close} commitCanvas={commitCanvas} notice={notice}/>
}
