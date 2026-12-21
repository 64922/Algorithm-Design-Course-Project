import {useEffect, useRef, useState, type MutableRefObject, type ReactNode} from 'react'
import {
  ArrowLeft, ChartNoAxesColumn, ChevronDown, GitCompareArrows, Lock, Maximize2,
  Minimize2, TriangleAlert, Unlock,
} from 'lucide-react'
import {ApiError} from '../services/conversations'
import {
  formatYuan, modifyTrip, type CanvasComparison, type CanvasData, type ComparisonOption,
} from '../services/canvas'
import type {ServerCompareView} from './serverCompareState'
import {
  displayBudgetLimit, durationMinutes, measureCombination, parseSelectionText,
} from './serverCompareModel'
import {
  OptionAction, OptionPrice, OptionScore, OptionTime, OptionTitle, SegmentCaption,
  TimeBand, profileLabel, toneOf,
} from './serverCompareParts'
import './compare.css'

type Props = {
  canvas: CanvasData
  view: ServerCompareView
  commitCanvas: (next: CanvasData) => void
  back: () => void
  adopt: () => void
  notice: (message: string) => void
  onRetry?: () => void
  interpreterRef?: MutableRefObject<((text: string) => boolean) | null>
}

function warningFor(comparison: CanvasComparison | null): string {
  if (!comparison) return '暂无可比较候选，请先查询或重新规划方案。'
  if (comparison.adoptable && comparison.status === 'RECOMMENDED' && !comparison.unavailableReason) {
    return ''
  }
  if (comparison.unavailableReason) return comparison.unavailableReason
  if (comparison.status !== 'RECOMMENDED') {
    const parts: string[] = []
    if (comparison.relaxation?.budgetIncrementDisplay) {
      parts.push(`预算至少增加 ${comparison.relaxation.budgetIncrementDisplay}`)
    }
    if (comparison.relaxation?.timeAdjustmentDisplay) {
      parts.push(`时间条件至少放宽 ${comparison.relaxation.timeAdjustmentDisplay}`)
    }
    if (!parts.length && comparison.relaxation?.suggestions[0]) {
      parts.push(comparison.relaxation.suggestions[0].message)
    }
    if (!parts.length && comparison.informationGaps[0]) parts.push(comparison.informationGaps[0])
    if (parts.length) {
      return `当前没有可行推荐方案（${parts.join('；')}），请调整条件后重新规划；暂不可采用。`
    }
    return '当前没有可行推荐方案，请调整条件后重新规划。'
  }
  if (!comparison.options.length) return '暂无可比较候选，请先查询或重新规划方案。'
  return '当前候选均不满足预算、日期、换乘或余票条件，暂不可采用。'
}

export function ServerCompare({
  canvas, view, commitCanvas, back, adopt, notice, onRetry, interpreterRef,
}: Props) {
  const comparison = canvas.comparison
  const orderedSegments = [...canvas.segments].sort((a, b) => a.position - b.position)
  const segmentCount = orderedSegments.length
  const rows = comparison?.options ?? []
  const mismatch = comparison !== null && comparison !== undefined && (
    comparison.resultSetId !== canvas.resultSetId
    || comparison.planId !== canvas.planId
    || comparison.revision !== canvas.revision
  )
  const warning = mismatch
    ? '方案对比结果与当前行程不一致，请重新对比后再选择。'
    : warningFor(comparison)
  const blocked = !comparison || !comparison.adoptable
    || comparison.status !== 'RECOMMENDED' || mismatch
  const [pending, setPending] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const lastSetRef = useRef<string | null>(comparison?.resultSetId ?? null)

  useEffect(() => {
    const next = comparison?.resultSetId ?? null
    if (lastSetRef.current !== next) {
      lastSetRef.current = next
      view.clearSelection()
      setSubmitError('')
    }
  }, [comparison?.resultSetId, view])

  const current = view.mix.length === segmentCount && view.mix.every(index => rows[index])
    ? view.mix : []
  const custom = comparison && current.length ? measureCombination(canvas, comparison, current) : null
  const budgetLimit = displayBudgetLimit(canvas)
  const cities = orderedSegments.length
    ? [orderedSegments[0].origin.city, ...orderedSegments.map(segment => segment.destination.city)]
    : []
  const maxTotal = Math.max(...rows.map(option => option.totalPriceFen ?? 0), 0)
  const firstLeg = orderedSegments[0]?.legs[0]

  async function submitSelection(selection: {option_id?: string; segment_option_ids?: string[]}) {
    if (!comparison || pending) return
    setPending(true)
    setSubmitError('')
    try {
      const result = await modifyTrip(canvas.planId, {
        expectedRevision: canvas.revision,
        changes: {selection: {result_set_id: comparison.resultSetId, ...selection}},
      })
      if (!result.canvas) {
        setSubmitError('服务未返回最新画布，请稍后重试')
        return
      }
      view.clearSelection()
      commitCanvas(result.canvas)
      adopt()
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409 && caught.code === 'REVISION_CONFLICT') {
        const latest = caught.latestRevision ?? canvas.revision + 1
        const message = `检测到计划已在其他位置更新（最新版本 ${latest}），本次采用未应用，原方案与组合已保留。`
        setSubmitError(message)
        notice(message)
      } else {
        const message = caught instanceof Error && caught.message
          ? caught.message : '采用方案失败，请稍后重试'
        setSubmitError(message)
        notice(message)
      }
    } finally {
      setPending(false)
    }
  }

  function adoptOption(option: ComparisonOption) {
    if (pending) return
    if (!comparison || blocked) {
      notice(warning || comparison?.unavailableReason || '当前方案对比结果暂不可采用。')
      return
    }
    if (!option.adoptable) {
      notice(option.unavailableReason || '该方案当前不可采用。')
      return
    }
    const optionIndex = rows.indexOf(option)
    if (view.locks.length && (
      !current.length || view.locks.some(index => current[index] !== optionIndex)
    )) {
      notice('需要替换的行程段已锁定，请先解锁。')
      return
    }
    void submitSelection({option_id: option.optionId})
  }

  function adoptCombo(mix: number[] = current) {
    if (pending) return
    if (!comparison || blocked) {
      notice(warning || comparison?.unavailableReason || '当前方案对比结果暂不可采用。')
      return
    }
    if (!mix.length) {
      notice('请先指定要组合的行程段。')
      return
    }
    const measured = measureCombination(canvas, comparison, mix)
    if (!measured || measured.problem) {
      notice(measured?.problem || '请先指定要组合的行程段。')
      return
    }
    void submitSelection({segment_option_ids: mix.map(index => rows[index].optionId)})
  }

  function segmentLabel(index: number): string {
    if (segmentCount === 2) return index === 0 ? '去程' : '返程'
    return `第 ${index + 1} 段`
  }

  function selectSegment(segmentIndex: number, optionIndex: number) {
    if (pending || view.locks.includes(segmentIndex)) return
    const next = orderedSegments.map((_, index) =>
      index === segmentIndex ? optionIndex : current[index] ?? 0)
    view.setMix(next)
    setSubmitError('')
  }

  function toggleLock(segmentIndex: number) {
    const locked = view.locks.includes(segmentIndex)
    view.setLocks(locked
      ? view.locks.filter(index => index !== segmentIndex)
      : [...view.locks, segmentIndex].sort((a, b) => a - b))
  }

  function compose(nextMix: number[], preferAdopt: boolean): boolean {
    if (!comparison) return true
    if (blocked) {
      notice(warning || comparison.unavailableReason || '当前方案对比结果暂不可采用。')
      return true
    }
    if (view.locks.some(index => current.length > 0 && current[index] !== nextMix[index])) {
      notice('需要替换的行程段已锁定，请先解锁。')
      return true
    }
    if (preferAdopt) {
      const measured = measureCombination(canvas, comparison, nextMix)
      if (!measured || measured.problem) {
        notice(measured?.problem || '请先指定要组合的行程段。')
        return true
      }
      view.setMix(nextMix)
      void adoptCombo(nextMix)
      return true
    }
    view.setMix(nextMix)
    const measured = measureCombination(canvas, comparison, nextMix)
    if (!measured) {
      notice('请先指定要组合的行程段。')
    } else if (measured.problem) {
      notice(measured.problem)
    } else {
      const total = measured.totalFen === null ? '待核实' : formatYuan(measured.totalFen)
      notice(`已组合，合计 ${total}，用时 ${durationMinutes(measured.minutes)}。`)
    }
    return true
  }

  function interpret(raw: string): boolean {
    const text = raw.trim()
    if (!text) return false
    const fuzzy = /不要太晚|别太晚|晚一点|早一点|稍晚|稍早|太晚/.test(text)
      && !/\d{1,2}\s*[:：]\s*\d{2}|\d{1,2}\s*点/.test(text)
    if (fuzzy) {
      notice('请给出具体到站或出发时刻，我再帮你核对。')
      return true
    }
    const compareCue = /为什么|评分|打分|锁定|解锁|组合|第[一二三四1234]|最便宜|便宜|最快|综合推荐|经济|时间优先|舒适|备选|采用|选择|选|就要|就用|就第|用第|重试|重新查询|重新比较|取消组合/.test(text)
    if (!compareCue) return false
    if (!comparison) {
      if (/重试|重新查询|重新比较/.test(text)) {
        notice('正在重新获取方案对比结果…')
        onRetry?.()
        return true
      }
      notice('暂无可比较候选，请先查询或重新规划方案。')
      return true
    }
    if (mismatch) {
      notice('方案对比结果与当前行程不一致，请重新对比后再选择。')
      return true
    }
    if (/为什么|评分|打分/.test(text)) {
      view.setScore(true)
      notice('已展开五项评分依据。')
      return true
    }
    if (/不要选|别选|不采用|不喜欢/.test(text)) {
      notice('已保留原方案，请告诉我想调整的条件。')
      return true
    }
    if (/取消组合/.test(text)) {
      view.clearSelection()
      setSubmitError('')
      notice('已取消组合。')
      return true
    }
    if (/重试|重新查询|重新比较/.test(text) && blocked) {
      notice('正在重新获取方案对比结果…')
      onRetry?.()
      return true
    }
    if (/锁定|解锁/.test(text)) {
      let index: number | null = null
      if (/去程/.test(text)) index = 0
      else if (/返程|回程|回来/.test(text)) index = segmentCount - 1
      else {
        const ordinal = text.match(/第\s*([一二三四1234])\s*段/)
        if (ordinal) index = ['一', '二', '三', '四'].indexOf(ordinal[1]) >= 0
          ? ['一', '二', '三', '四'].indexOf(ordinal[1])
          : Number(ordinal[1]) - 1
      }
      if (index === null && segmentCount === 1) index = 0
      if (index === null) {
        notice('请说明锁定去程还是返程。')
        return true
      }
      if (index < 0 || index >= segmentCount) {
        notice(`当前仅有 ${segmentCount} 个行程段。`)
        return true
      }
      const locking = !/解锁/.test(text)
      if (locking && !rows.length) {
        notice('暂无可组合的候选方案。')
        return true
      }
      if (locking && !current.length) view.setMix(orderedSegments.map(() => 0))
      view.setLocks(locking
        ? [...new Set([...view.locks, index])].sort((a, b) => a - b)
        : view.locks.filter(item => item !== index))
      notice(locking ? `已锁定${segmentLabel(index)}。` : `已解锁${segmentLabel(index)}。`)
      return true
    }
    if (/采用组合|选组合|选用组合|使用组合|就用组合/.test(text)) {
      if (blocked) {
        notice(warning || comparison.unavailableReason || '当前方案对比结果暂不可采用。')
        return true
      }
      if (!current.length || !custom) {
        notice('请先指定要组合的行程段。')
        return true
      }
      if (custom.problem) {
        notice(custom.problem)
        return true
      }
      void adoptCombo()
      return true
    }
    const parsed = parseSelectionText(text, comparison, segmentCount)
    if (!parsed) return false
    if (parsed.kind === 'ambiguous') {
      notice(parsed.message)
      return true
    }
    if (blocked) {
      notice(warning || comparison.unavailableReason || '当前方案对比结果暂不可采用。')
      return true
    }
    if (parsed.kind === 'combo') {
      const next = orderedSegments.map((_, index) => {
        if (index === 0) return parsed.outbound
        if (index === segmentCount - 1) return parsed.ret
        return 0
      })
      return compose(next, /采用|就要|就用/.test(text))
    }
    if (!/采用|选择|选|就要|就用|就第|用第|我要/.test(text)) {
      const option = rows[parsed.index]
      const total = option?.totalPriceFen === null || option?.totalPriceFen === undefined
        ? '待核实' : formatYuan(option.totalPriceFen)
      notice(`第${['一', '二', '三'][parsed.index] ?? parsed.index + 1}套合计 ${total}。`)
      return true
    }
    const option = rows[parsed.index]
    if (!option) {
      notice(`当前仅有 ${rows.length} 套，请按画布中的编号选择。`)
      return true
    }
    if (!option.adoptable) {
      notice(option.unavailableReason || '该方案当前不可采用。')
      return true
    }
    if (view.locks.some(index => current.length > 0 && current[index] !== parsed.index)) {
      notice('需要替换的行程段已锁定，请先解锁。')
      return true
    }
    void submitSelection({option_id: option.optionId})
    return true
  }

  if (interpreterRef) interpreterRef.current = interpret

  function cols(render: (option: ComparisonOption, index: number) => ReactNode) {
    return <div className="cpCols" style={{gridTemplateColumns: `repeat(${Math.max(1, rows.length)},minmax(0,1fr))`}}>
      {rows.map((option, index) => <div className="cpCell" key={option.optionId} data-tone={toneOf(option)}>
        {render(option, index)}
      </div>)}
    </div>
  }

  function legBlock(option: ComparisonOption, segmentIndex: number, optionIndex: number) {
    const active = current[segmentIndex] === optionIndex
    const locked = view.locks.includes(segmentIndex)
    return <div className="cpLeg">
      <TimeBand option={option} rows={rows} orderedSegments={orderedSegments} segmentIndex={segmentIndex}/>
      {segmentCount > 1 && <div className="cpPick">
        <button disabled={pending || (locked && !active)} aria-pressed={active}
          onClick={() => selectSegment(segmentIndex, optionIndex)}>
          {active ? '已选此段' : current.length ? '换为此段' : '选入组合'}
        </button>
        {active && <button title={locked ? '解锁此段' : '锁定此段'}
          onClick={() => toggleLock(segmentIndex)}>
          {locked ? <Lock/> : <Unlock/>}
        </button>}
      </div>}
    </div>
  }

  return <aside className="cp cpC" style={{width: view.wide ? '100%' : view.width + '%'}}>
    {!view.wide && <div className="grip" role="separator" tabIndex={0} aria-orientation="vertical"
      aria-label="调整对比宽度" aria-valuenow={Math.round(view.width)}
      onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={event => {
        if (event.currentTarget.hasPointerCapture(event.pointerId)) {
          view.resize((innerWidth - event.clientX) / (innerWidth - 72) * 100)
        }
      }}
      onKeyDown={event => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          view.resize(view.width + (event.key === 'ArrowLeft' ? 2 : -2))
        }
      }}/>}
    <div className="cpHead">
      <button title="返回行程" onClick={back}><ArrowLeft/></button>
      <h2>方案对比</h2>
      <span>{canvas.passengers.length} 人 · {firstLeg?.seatTypeName ?? '席别待定'}
        {budgetLimit !== null ? ' · 预算 ' + formatYuan(budgetLimit) : ''}</span>
      <div className="grow"/>
      <button title={view.wide ? '恢复分栏' : '展开对比'}
        onClick={() => view.setWide(!view.wide)}>
        {view.wide ? <Minimize2/> : <Maximize2/>}
      </button>
    </div>
    <div className="cpScroll">
      <div className="cpWrap">
        <div className="cpOptions">
          <b>{cities.join(' → ')}</b>
          <div className="grow"/>
          <button aria-expanded={view.score} onClick={() => view.setScore(!view.score)}>
            <ChartNoAxesColumn/>为什么推荐<ChevronDown/>
          </button>
          <button aria-expanded={view.detail} onClick={() => view.setDetail(!view.detail)}>
            分段详情<ChevronDown/>
          </button>
        </div>
        {warning && <div className="cpWarn" aria-live="polite"><TriangleAlert/>{warning}
          <button onClick={() => onRetry?.()}>重试</button>
          {!comparison && <button onClick={back}>检查行程</button>}
        </div>}
        {submitError && <div className="cpWarn" role="alert" aria-live="assertive">
          <TriangleAlert/>{submitError}
          <button onClick={() => {setSubmitError(''); onRetry?.()}}>
            {submitError.includes('最新版本') ? '加载最新版本' : '重试'}
          </button>
        </div>}
        {!!rows.length && <>
          <div className="cpNote">
            {profileLabel(comparison?.profile ?? '')}
            {'　·　共 '}{comparison?.feasibleCount ?? 0}{' 个可行组合，展示 '}{rows.length}{' 套'}
            {rows.length === 1 && '　·　仅一套推荐，已按时间、预算及余票筛选。'}
            {'　·　耗时含换乘，不含游玩停留'}
          </div>
          {view.score && comparison && <div className="cpWhy">
            在 {comparison.feasibleCount} 个可行组合中，{comparison.paretoOptionIds.length} 个不被其他组合全面超越。
            价格和耗时按候选范围换算，越低越好。时间按出发偏好计分，换乘便利按 1 ÷（1 + 换乘次数）计分。
            各项显示得分 / 权重。{comparison.notes[0] ? ` ${comparison.notes[0]}` : ''}
          </div>}
          {cols((option, index) => <article data-tone={toneOf(option)}>
            <div className="cpLine">
              <OptionTitle option={option} index={index}/>
              <OptionAction option={option} disabled={pending || blocked || !option.adoptable}
                onAdopt={() => adoptOption(option)}/>
            </div>
            <div className="cpPair">
              <OptionPrice option={option} budgetLimit={budgetLimit} maxTotal={maxTotal}/>
              <OptionTime option={option}/>
            </div>
          </article>)}
          {view.score && cols(option => <OptionScore option={option} profile={comparison?.profile}/>)}
          {view.detail && orderedSegments.map((_, segmentIndex) => <section key={segmentIndex}>
            <SegmentCaption orderedSegments={orderedSegments} segmentIndex={segmentIndex}
              segmentCount={segmentCount} cities={cities}/>
            {cols((option, optionIndex) => legBlock(option, segmentIndex, optionIndex))}
          </section>)}
        </>}
      </div>
    </div>
    {custom && comparison && <div className="cpDock">
      <GitCompareArrows/>
      <div>
        <b>我的组合　{custom.totalFen === null ? '待核实' : formatYuan(custom.totalFen)} · {durationMinutes(custom.minutes)}</b>
        <div>{custom.problem || custom.segments.map(item =>
          item.segment.legs.map(leg => leg.trainNumber).join('/') + '（0' + (item.optionIndex + 1) + '）'
        ).join(' → ')}</div>
      </div>
      <div className="grow"/>
      <button onClick={() => {
        view.clearSelection(); setSubmitError('')
      }}>取消组合</button>
      <button className="primary" disabled={pending || !!custom.problem || blocked}
        onClick={() => adoptCombo()}>采用组合</button>
    </div>}
  </aside>
}
