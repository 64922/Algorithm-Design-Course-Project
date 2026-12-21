import {useState} from 'react'
import {Bookmark,CalendarDays,Check,ChevronDown,Columns2,Ellipsis,SlidersHorizontal,Users,X} from 'lucide-react'
import {CityPhoto} from '../Cities'
import {ApiError} from '../services/conversations'
import {formatYuan, sourceLabel, type CanvasData} from '../services/canvas'
import {copyTrip, getTripDetail, saveTrip, tripErrorMessage} from '../services/trips'
import {SaveTripDialog} from '../trips/ServerTripDialogs'
import {dateLabel} from './model'
import {ServerEditor} from './Editor'
import {SegmentBlock} from './ServerTicket'
import {dayDiff,localClock,queryTime} from './serverTime'
import './planner.css'

type Props = {
  canvas: CanvasData
  width: number
  resize: (value: number) => void
  tab: (mode: number) => void
  commitCanvas: (canvas: CanvasData, options?: {allowNewPlan?: boolean}) => void
  notice: (message: string) => void
  conversationId?: string | null
  resumed?: boolean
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

export function ServerPlanner({
  canvas, width, resize, tab, commitCanvas, notice, conversationId = null, resumed = false,
}: Props) {
  const [photo, pick] = useState(0)
  const [compact, shrink] = useState(false)
  const [editing, setEditor] = useState(false)
  const [more, menu] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [saveConflict, setSaveConflict] = useState<{latestRevision: number; message: string} | null>(null)
  const [saveDialog, setSaveDialog] = useState(false)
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
  const saved = canvas.status === 'SAVED'

  function copySummary() {
    const lines = segments.map(segment => {
      const trains = segment.legs.map(leg => `${leg.trainNumber} ${leg.originStation.name} ${localClock(leg.departureAt)} → ${leg.destinationStation.name} ${localClock(leg.arrivalAt)}`).join('，同站换乘 ')
      return `${dateLabel(segment.departureDate)}　${trains}`
    })
    const text = [canvas.title, `${canvas.passengers.map(p => p.displayName).join('、')}`, ...lines, `模拟合计 ${total === null ? '待核实' : formatYuan(total)}`].join('\n')
    void navigator.clipboard.writeText(text).then(() => notice('摘要已复制')).catch(() => notice('剪贴板不可用'))
    menu(false)
  }

  function handleSaveError(caught: unknown) {
    if (caught instanceof ApiError && caught.status === 409 && caught.code === 'REVISION_CONFLICT') {
      const latest = caught.latestRevision ?? canvas.revision + 1
      const message = `检测到计划已在其他位置更新（最新版本 ${latest}），保存未生效，原计划已保留。`
      setSaveConflict({latestRevision: latest, message})
      setSaveDialog(false)
      notice(`检测到计划已在其他位置更新（最新版本 ${latest}），请加载最新版本后重试`)
      return
    }
    const message = tripErrorMessage(caught, '保存计划失败，请稍后重试')
    setSaveError(message)
    notice(message)
  }

  async function savePlan(successNotice: string) {
    if (saving) return
    setSaving(true)
    setSaveError('')
    setSaveConflict(null)
    try {
      const result = await saveTrip(canvas.planId, canvas.revision)
      commitCanvas(result.canvas)
      setSaveDialog(false)
      notice(successNotice)
    } catch (caught) {
      handleSaveError(caught)
    } finally {
      setSaving(false)
    }
  }

  async function copyPlan() {
    if (saving) return
    setSaving(true)
    setSaveError('')
    setSaveConflict(null)
    try {
      const result = await copyTrip(canvas.planId, {
        expectedRevision: canvas.revision,
        conversationId: conversationId ?? undefined,
        restoreOriginal: true,
      })
      commitCanvas(result.canvas, {allowNewPlan: true})
      setSaveDialog(false)
      notice('已另存副本')
    } catch (caught) {
      handleSaveError(caught)
    } finally {
      setSaving(false)
    }
  }

  async function loadLatestSave() {
    if (saving) return
    setSaving(true)
    setSaveError('')
    try {
      const detail = await getTripDetail(canvas.planId)
      commitCanvas(detail.canvas)
      setSaveConflict(null)
      notice(`已加载最新版本 ${detail.canvas.revision}`)
    } catch (caught) {
      setSaveError(tripErrorMessage(caught, '加载最新版本失败，请稍后重试'))
    } finally {
      setSaving(false)
    }
  }

  function onSaveClick() {
    if (saving) return
    if (saved) {
      notice('计划已保存')
      return
    }
    if (resumed) {
      setSaveError('')
      setSaveConflict(null)
      setSaveDialog(true)
      return
    }
    void savePlan('已保存到我的行程')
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
      {saveConflict && <div className="prConflict" role="alert">
        <span>{saveConflict.message}</span>
        <button onClick={() => void loadLatestSave()} disabled={saving}>加载最新版本</button>
      </div>}
      {saveError && !saveDialog && <div className="prConflict" role="alert">{saveError}</div>}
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
      <button title="对比方案" onClick={() => tab(2)}><Columns2/>对比方案</button>
      <button className="prPrimary" title="保存计划" disabled={saving} onClick={onSaveClick}>
        {saved ? <Check/> : <Bookmark/>}{saving ? '正在保存…' : saved ? '已保存' : '保存计划'}
      </button>
      <button title="更多操作" aria-expanded={more} onClick={() => menu(!more)}><Ellipsis/></button>
      {more && <div className="prMenu">
        <button onClick={copySummary}>复制行程摘要</button>
        <button onClick={() => {menu(false); onSaveClick()}}>保存计划</button>
      </div>}
    </div>
    {editing && <ServerEditorEntry canvas={canvas} close={() => setEditor(false)} commitCanvas={commitCanvas} notice={notice}/>}
    {saveDialog && <SaveTripDialog title={canvas.title} pending={saving} error={saveError}
      onClose={() => {if (!saving) setSaveDialog(false)}}
      onUpdate={() => void savePlan('已保存行程')}
      onCopy={() => void copyPlan()}/>}
  </aside>
}

function ServerEditorEntry({canvas, close, commitCanvas, notice}: {
  canvas: CanvasData
  close: () => void
  commitCanvas: (canvas: CanvasData, options?: {allowNewPlan?: boolean}) => void
  notice: (message: string) => void
}) {
  return <ServerEditor canvas={canvas} close={close} commitCanvas={commitCanvas} notice={notice}/>
}
