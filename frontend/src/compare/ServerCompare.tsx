import {useEffect, useRef, useState, type MutableRefObject, type ReactNode} from 'react'
import {
  ArrowLeft, ChartNoAxesColumn, ChevronDown, GitCompareArrows, Lock, Maximize2,
  Minimize2, TriangleAlert, Unlock,
} from 'lucide-react'
import {ApiError} from '../services/conversations'
import {
  formatYuan, modifyTrip, type CanvasData, type ComparisonOption,
} from '../services/canvas'
import type {ServerCompareView} from './serverCompareState'
import {
  displayBudgetLimit, durationMinutes, measureCombination,
} from './serverCompareModel'
import {
  combinationNotice, interpretCompareText, warningFor,
} from './serverCompareText'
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
    notice(combinationNotice(canvas, comparison, nextMix))
    return true
  }

  const textDeps = {
    canvas, comparison, mismatch, blocked, warning, rows, orderedSegments, segmentCount,
    locks: view.locks, mix: view.mix, current, custom,
    setScore: view.setScore, clearSelection: view.clearSelection, setMix: view.setMix,
    setLocks: view.setLocks, clearSubmitError: () => setSubmitError(''), notice, onRetry,
    adoptOption: (option: ComparisonOption) => { void submitSelection({option_id: option.optionId}) },
    adoptCombo: () => { void adoptCombo() },
    compose,
  }

  function interpret(raw: string): boolean {
    return interpretCompareText(raw, textDeps)
  }

  useEffect(() => {
    if (!interpreterRef) return
    interpreterRef.current = interpret
    return () => {
      if (interpreterRef.current === interpret) interpreterRef.current = null
    }
  })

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
