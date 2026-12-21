import {useEffect, useRef, useState} from 'react'
import {Activity,Braces,Database,FlaskConical,ArrowRight,Play,Network} from 'lucide-react'
import {
  getConversationRetrieval,
  getConversationTrace,
  getExperimentDetail,
  labErrorMessage,
  listExperiments,
  previewNlpParse,
  searchRetrieval,
  type ConversationTrace,
  type ExperimentDetail,
  type ExperimentDiagnostic,
  type ExperimentItem,
  type NlpParseView,
  type RetrievalAnalysis,
  type RetrievalRead,
} from '../services/lab'
import {
  EXPERIMENT_GROUPS,
  buildAnnotationMarks,
  buildExperimentRows,
  formatDuration,
  formatMetric,
  formatValue,
  nlpModeLabel,
  retrievalModeLabel,
  taskStatusLabel,
  usageText,
} from './labModel'

const samples = ['周六从武汉到上海，两个人，票价多少？', '从南京到杭州，几点出发，坐多久？', '第二趟几点到？']
const retrievalSamples = ['如何改签？', '学生优惠票', '宠物托运']
const tabs = ['NLP 解析', '对话追踪', '检索分析', '模型评估']
const icons = [Braces, Network, Database, FlaskConical]

type Props = {conversationId?: string | null}

function urlParam(name: string): string | null {
  try {
    return new URLSearchParams(location.search).get(name)
  } catch {
    return null
  }
}

function shortId(value: string): string {
  return value.length > 12 ? value.slice(0, 8) : value
}

function ErrorLine({message, onRetry}: {message: string; onRetry: () => void}) {
  return <p role="alert" className="sxNotice">{message} <button onClick={onRetry}>重试</button></p>
}

export function ServerLab({conversationId}: Props) {
  const [tab, go] = useState(0)
  const selectedConversation = urlParam('lab_conversation') ?? urlParam('conversation_id') ?? conversationId ?? null
  const selectedRun = urlParam('lab_run') ?? urlParam('run_id')

  const [nlpQuery, typeNlp] = useState('')
  const [nlp, setNlp] = useState<NlpParseView | null>(null)
  const [nlpLoading, setNlpLoading] = useState(false)
  const [nlpError, setNlpError] = useState('')
  const nlpSeq = useRef(0)

  async function runNlp(text: string) {
    const value = text.trim()
    if (!value) return
    const seq = ++nlpSeq.current
    setNlpLoading(true)
    setNlpError('')
    try {
      const result = await previewNlpParse(value, selectedConversation)
      if (seq === nlpSeq.current) setNlp(result)
    } catch (error) {
      if (seq === nlpSeq.current) setNlpError(labErrorMessage(error, '解析失败，请稍后重试'))
    } finally {
      if (seq === nlpSeq.current) setNlpLoading(false)
    }
  }

  const [trace, setTrace] = useState<ConversationTrace | null>(null)
  const [traceLoading, setTraceLoading] = useState(false)
  const [traceError, setTraceError] = useState('')
  const [traceStep, selectTraceStep] = useState(0)
  const [traceReload, reloadTrace] = useState(0)
  useEffect(() => {
    if (tab !== 1 || !selectedConversation) return
    let cancelled = false
    setTraceLoading(true)
    setTraceError('')
    setTrace(null)
    getConversationTrace(selectedConversation, selectedRun).then(result => {
      if (cancelled) return
      setTrace(result)
      selectTraceStep(0)
    }).catch(error => {
      if (!cancelled) setTraceError(labErrorMessage(error, '加载执行追踪失败，请稍后重试'))
    }).finally(() => {
      if (!cancelled) setTraceLoading(false)
    })
    return () => { cancelled = true }
  }, [tab, selectedConversation, selectedRun, traceReload])

  const [retrievalQuery, typeRetrieval] = useState('开车后还能退票吗？')
  const [conversationRetrieval, setConversationRetrieval] = useState<RetrievalRead | null>(null)
  const [retrieval, setRetrieval] = useState<RetrievalAnalysis | null>(null)
  const [retrievalFrom, setRetrievalFrom] = useState<'conversation' | 'diagnostic' | null>(null)
  const [retrievalLoading, setRetrievalLoading] = useState(false)
  const [retrievalError, setRetrievalError] = useState('')
  const retrievalSeq = useRef(0)

  useEffect(() => {
    if (tab !== 2 || !selectedConversation) return
    let cancelled = false
    setRetrievalLoading(true)
    setRetrievalError('')
    getConversationRetrieval(selectedConversation, selectedRun).then(result => {
      if (cancelled) return
      setConversationRetrieval(result)
      if (result.available && result.analysis) {
        setRetrieval(result.analysis)
        setRetrievalFrom('conversation')
      }
    }).catch(error => {
      if (!cancelled) setRetrievalError(labErrorMessage(error, '加载检索分析失败，请稍后重试'))
    }).finally(() => {
      if (!cancelled) setRetrievalLoading(false)
    })
    return () => { cancelled = true }
  }, [tab, selectedConversation, selectedRun])

  function retryRetrieval() {
    if (retrievalFrom === 'diagnostic') {
      void runRetrievalSearch(retrievalQuery)
      return
    }
    if (!selectedConversation) return
    setRetrievalError('')
    getConversationRetrieval(selectedConversation, selectedRun).then(result => {
      setConversationRetrieval(result)
      if (result.available && result.analysis) {
        setRetrieval(result.analysis)
        setRetrievalFrom('conversation')
      }
    }).catch(error => setRetrievalError(labErrorMessage(error, '加载检索分析失败，请稍后重试')))
  }

  async function runRetrievalSearch(text: string) {
    const value = text.trim()
    if (!value) return
    const seq = ++retrievalSeq.current
    setRetrievalLoading(true)
    setRetrievalError('')
    try {
      const result = await searchRetrieval(value)
      if (seq !== retrievalSeq.current) return
      setRetrieval(result.analysis)
      setRetrievalFrom('diagnostic')
    } catch (error) {
      if (seq === retrievalSeq.current) {
        setRetrievalError(labErrorMessage(error, '检索诊断失败，请稍后重试'))
      }
    } finally {
      if (seq === retrievalSeq.current) setRetrievalLoading(false)
    }
  }

  const [experiments, setExperiments] = useState<{items: ExperimentItem[]; diagnostics: ExperimentDiagnostic[]} | null>(null)
  const [evalLoading, setEvalLoading] = useState(false)
  const [evalError, setEvalError] = useState('')
  const [evalReload, reloadExperiments] = useState(0)
  const [evalGroup, setEvalGroup] = useState(0)
  const [selectedExperiment, selectExperiment] = useState('')
  const [detail, setDetail] = useState<ExperimentDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [detailReload, reloadDetail] = useState(0)
  const [detailMore, setDetailMore] = useState(false)

  useEffect(() => {
    if (tab !== 3) return
    let cancelled = false
    setEvalLoading(true)
    setEvalError('')
    listExperiments().then(result => {
      if (!cancelled) setExperiments(result)
    }).catch(error => {
      if (!cancelled) setEvalError(labErrorMessage(error, '加载实验产物失败，请稍后重试'))
    }).finally(() => {
      if (!cancelled) setEvalLoading(false)
    })
    return () => { cancelled = true }
  }, [tab, evalReload])

  useEffect(() => {
    if (!experiments) return
    const rows = buildExperimentRows(evalGroup, experiments.items, experiments.diagnostics)
    if (rows.some(row => row.found && row.experimentId === selectedExperiment)) return
    const first = rows.find(row => row.found)
    selectExperiment(first?.experimentId ?? '')
  }, [experiments, evalGroup, selectedExperiment])

  useEffect(() => {
    if (!selectedExperiment) {
      setDetail(null)
      setDetailError('')
      return
    }
    let cancelled = false
    setDetail(null)
    setDetailError('')
    setDetailLoading(true)
    getExperimentDetail(selectedExperiment, {limit: 10, offset: 0}).then(result => {
      if (!cancelled) setDetail(result)
    }).catch(error => {
      if (!cancelled) setDetailError(labErrorMessage(error, '加载实验详情失败，请稍后重试'))
    }).finally(() => {
      if (!cancelled) setDetailLoading(false)
    })
    return () => { cancelled = true }
  }, [selectedExperiment, detailReload])

  async function loadMoreCounterexamples() {
    if (!detail || detailMore) return
    setDetailMore(true)
    setDetailError('')
    try {
      const next = await getExperimentDetail(selectedExperiment, {
        limit: 10, offset: detail.counterexamples.items.length,
      })
      setDetail(previous => previous ? {
        ...next,
        counterexamples: {
          ...next.counterexamples,
          items: [...previous.counterexamples.items, ...next.counterexamples.items],
        },
      } : next)
    } catch (error) {
      setDetailError(labErrorMessage(error, '加载更多反例失败，请稍后重试'))
    } finally {
      setDetailMore(false)
    }
  }

  useEffect(() => {
    setNlp(null)
    setNlpError('')
    setNlpLoading(false)
    nlpSeq.current += 1
    setTrace(null)
    setTraceError('')
    setConversationRetrieval(null)
    setRetrieval(null)
    setRetrievalFrom(null)
    setRetrievalError('')
    retrievalSeq.current += 1
  }, [selectedConversation, selectedRun])

  function changeTab(next: number) {
    go(next)
  }

  const marks = nlp ? buildAnnotationMarks(nlp.text, nlp.entities, nlp.slots, nlp.realPrediction) : []
  const chars = nlp ? [...nlp.text] : []
  const markColors = chars.map(() => -1)
  for (const mark of marks) {
    for (let index = mark.start; index < mark.end; index += 1) {
      if (markColors[index] === -1) markColors[index] = mark.color
    }
  }
  const traceTasks = trace?.run?.tasks ?? []
  const currentTask = traceTasks[traceStep] ?? traceTasks[0]
  const evalRows = experiments ? buildExperimentRows(evalGroup, experiments.items, experiments.diagnostics) : []
  const selectedItem = experiments?.items.find(item => item.experimentId === selectedExperiment) ?? null

  return <div className="sx scroll"><div className="sxWrap">
    <div className="sxLab"><div><small><Activity/>　RAILMIND　 /　 LAB</small><h2>算法实验室</h2><p>解析语言、追踪任务，查看证据如何影响回答；全部为只读真实数据。</p></div>
    <svg viewBox="0 0 360 118" aria-hidden>{[0,1,2,3,4].map(i=>[0,1,2].map(j=><path key={i+'-'+j} d={'M10 '+(15+i*22)+' C100 '+(15+i*22)+' 90 '+(25+j*34)+' 174 '+(25+j*34)+' S255 59 340 59'} stroke="#81cfff" opacity=".35" fill="none"/>))}
    {[5,3,1].map((n,i)=>Array.from({length:n},(_,j)=><circle key={i+'-'+j} cx={10+i*165} cy={59+(j-(n-1)/2)*(i?34:22)} r="6" fill="#8ce3ff" stroke="#e3fcff"/>))}</svg></div>
    <div className="sxTabs">{tabs.map((title, i) => {const Icon = icons[i]; return <button key={title} aria-pressed={tab === i} onClick={() => changeTab(i)}><Icon/>{title}</button>})}</div>

    {(tab === 0 || tab === 2) && <section className="sxBox">
      <form className="sxLine" onSubmit={event => {
        event.preventDefault()
        if (tab === 0) void runNlp(nlpQuery)
        else void runRetrievalSearch(retrievalQuery)
      }}>
        <input aria-label="测试文本" value={tab === 0 ? nlpQuery : retrievalQuery}
          placeholder={tab === 0 ? '输入待解析文本' : '输入铁路知识问题'}
          onChange={event => tab === 0 ? typeNlp(event.target.value) : typeRetrieval(event.target.value)}/>
        <button className="sxBlue" disabled={!(tab === 0 ? nlpQuery.trim() : retrievalQuery.trim()) || (tab === 0 ? nlpLoading : retrievalLoading)}>
          <Play/>{tab ? '检索' : '解析'}
        </button>
      </form>
      <div className="sxExamples">{(tab ? retrievalSamples : samples).map(value =>
        <button key={value} onClick={() => {
          if (tab === 0) { typeNlp(value); void runNlp(value) }
          else { typeRetrieval(value); void runRetrievalSearch(value) }
        }}>{value}</button>)}</div>
      <p>示例按钮只提交真实只读请求；未运行模型或缺失数据会如实标注，不使用离线示例结果。</p>
    </section>}

    {tab === 0 && <>
      {nlpError && <ErrorLine message={nlpError} onRetry={() => void runNlp(nlpQuery)}/>}
      {nlpLoading && <p role="status">正在解析…</p>}
      <div className="sxPair">
        <section className="sxBox">
          <h3>实体标注 <small>{nlp ? nlpModeLabel(nlp.mode) : '尚未解析'}</small></h3>
          <div className="sxMarked">{nlp
            ? chars.map((char, index) => markColors[index] < 0
              ? char
              : <mark key={index} data-c={markColors[index]}>{char}</mark>)
            : '尚未解析。输入文本后点击“解析”，或点击示例提交真实只读请求。'}</div>
          <h3>意图集合 <small>{nlp ? (nlp.realPrediction ? '真实预测' : '规则演示') : '未运行'}</small></h3>
          {nlp ? <>
            {nlp.businessIntents.length
              ? nlp.businessIntents.map(value => <code key={value}>{value}</code>)
              : '未识别业务意图'}
            <p>模型多意图：{nlp.realPrediction
              ? (nlp.modelIntents.length ? nlp.modelIntents.map(value => <code key={value}>{value}</code>) : '模型未给出监督标签')
              : '模型未运行或已降级，不冒充预测。'}</p>
            {nlp.realPrediction && nlp.confidences
              ? <p>预测置信度：{Object.entries(nlp.confidences).map(([label, value]) =>
                <code key={label}>{label} {value.toFixed(4)}</code>)}</p>
              : <p>未提供预测置信度（不伪造数值）。</p>}
            {nlp.degraded && <p role="status">降级说明：{nlp.degradedReasons.join('、') || '服务未返回原因'}；辅助状态 {nlp.assistant.status}。</p>}
            {nlp.missingFields.length > 0 && <p>缺失字段：{nlp.missingFields.join('、')}</p>}
            {nlp.conflicts.length > 0 && <p>冲突：{nlp.conflicts.map(item => `${item.code}（${item.message}）`).join('；')}</p>}
          </> : <p>尚未调用解析服务。</p>}
        </section>
        <section className="sxBox">
          <h3>槽位与区间 <small>左闭右开</small></h3>
          {nlp ? <>
            {nlp.slots.map((slot, index) => <div className="sxRow" key={`${slot.objectKey}-${slot.field}-${index}`}>
              <span>{slot.field}</span>
              <b>{formatValue(slot.value)}</b>
              <code>{slot.start !== null && slot.end !== null ? `[${slot.start}, ${slot.end})` : '区间未知'}</code>
            </div>)}
            {!nlp.slots.length && <p>未识别到槽位</p>}
          </> : <p>等待解析结果。</p>}
        </section>
      </div>
      <section className="sxBox">
        <h3>状态差异 <small>{nlp ? (nlp.previousStateAvailable ? '上一轮会话状态 → 本轮预览（只读，不写入会话）' : '未关联会话 · 本轮新增字段（只读预览）') : '尚未解析'}</small></h3>
        {nlp ? (nlp.stateDiff.length
          ? nlp.stateDiff.map((item, index) => <div className="sxRow" key={`${item.objectKey}-${item.field}-${index}`}>
            <span>{item.field}</span>
            <b>{formatValue(item.previousValue)} → {formatValue(item.currentValue)}</b>
            <code>{item.op} · {item.objectKey}{item.source ? ` · ${item.source}` : ''}</code>
          </div>)
          : <p>无状态字段变化。</p>) : <p>解析后显示上一轮与本轮的状态字段差异。</p>}
      </section>
    </>}

    {tab === 1 && <section className="sxBox">
      <h3>真实执行追踪 <small>{trace?.run ? `${taskStatusLabel(trace.run.status)} · 总耗时 ${formatDuration(trace.run.durationMs)} · ${usageText(trace.run.tokenUsage)}` : '只读，不重放执行'}</small></h3>
      {!selectedConversation
        ? <p>当前尚未关联服务器会话。发送一条对话消息后，可在此查看该会话最新执行的真实追踪。</p>
        : traceLoading
          ? <p role="status">正在加载执行追踪…</p>
          : traceError
            ? <ErrorLine message={traceError} onRetry={() => reloadTrace(value => value + 1)}/>
            : !trace || !trace.available || !trace.run
              ? <p>当前会话暂无可追踪执行（诊断：{trace?.reason === 'NO_RUNS' ? '尚未产生执行记录' : trace?.reason ?? '无记录'}）。本页只读，不会重放或新建执行。</p>
              : <>
                <p>{trace.run.question ?? '（未记录本轮输入）'}</p>
                <p>状态 {taskStatusLabel(trace.run.status)} · 总耗时 {formatDuration(trace.run.durationMs)} · {usageText(trace.run.tokenUsage)}{trace.run.errorCode ? ` · 错误码 ${trace.run.errorCode}` : ''}</p>
                {traceTasks.length
                  ? <>
                    <div className="sxFlow">{traceTasks.map((task, index) =>
                      <button key={task.taskId} aria-pressed={index === traceStep} onClick={() => selectTraceStep(index)}>
                        <small>{String(index + 1).padStart(2, '0')} · 依赖 {task.dependsOn.length ? task.dependsOn.join('、') : '无'} · {taskStatusLabel(task.status)} · {formatDuration(task.durationMs)}</small>
                        {task.displayText}<ArrowRight/>
                      </button>)}</div>
                    {currentTask && <blockquote>
                      任务 {currentTask.taskId} · 工具 {currentTask.displayText}（{currentTask.tool}） · 状态 {taskStatusLabel(currentTask.status)} · 耗时 {formatDuration(currentTask.durationMs)} · 依赖 {currentTask.dependsOn.length ? currentTask.dependsOn.join('、') : '无'}
                      {currentTask.errorCode ? ` · 错误码 ${currentTask.errorCode}` : ''}{currentTask.errorType ? ` · 异常类型 ${currentTask.errorType}` : ''}
                      {currentTask.blockedBy.length ? ` · 阻塞依赖 ${currentTask.blockedBy.join('、')}` : ''}
                      {` · 结果状态 ${currentTask.resultStatus ?? '未知'} · 条目数 ${currentTask.itemCount ?? '未知'} · 任务 Token ${usageText(currentTask.usage)}`}
                    </blockquote>}
                  </>
                  : <p>本轮未调用工具任务（无工具 DAG 节点）；运行状态与 Token 如上。</p>}
                <p>状态 {trace.run.status} · 只读追踪，不展示模型内部推理、原始敏感参数或密钥。<button onClick={() => reloadTrace(value => value + 1)}>刷新</button></p>
              </>}
      {!selectedConversation && traceError && <ErrorLine message={traceError} onRetry={() => reloadTrace(value => value + 1)}/>}
      {!selectedConversation && traceLoading && <p role="status">正在加载执行追踪…</p>}
      {selectedConversation && !traceLoading && !traceError && !trace?.run?.question && trace?.run && <p>（未记录本轮输入）</p>}
    </section>}

    {tab === 2 && <section className="sxBox">
      <h3>检索分析 <small>{retrieval ? `${retrievalModeLabel(retrieval.mode)} · ${retrievalFrom === 'conversation' ? '同轮会话快照' : '只读诊断检索'}` : '尚未检索'}</small></h3>
      {retrievalLoading && <p role="status">正在检索…</p>}
      {retrievalError && <ErrorLine message={retrievalError} onRetry={retryRetrieval}/>}
      {!retrievalLoading && !retrieval && !retrievalError && <p>{selectedConversation && conversationRetrieval && !conversationRetrieval.available
        ? `当前会话暂无同轮检索快照（诊断：${conversationRetrieval.reason === 'NO_RETRIEVAL' ? '该会话最近执行未触发知识检索' : conversationRetrieval.reason ?? '无记录'}）。可输入问题执行只读诊断检索。`
        : '尚未检索。输入铁路知识问题并点击“检索”，结果来自后端真实检索服务（只读，不写会话、不触发训练）。'}</p>}
      {retrieval && <>
        <p>原问题：{retrieval.originalQuery || '未知'} · 补全问题：{retrieval.resolvedQuery || '未知'} · 条件：{Object.keys(retrieval.conditions).length ? Object.entries(retrieval.conditions).map(([key, value]) => `${key}=${value}`).join('，') : '无'}{retrieval.category ? ` · 分类：${retrieval.category}` : ''}</p>
        {(retrieval.degraded || retrieval.degradedReasons.length > 0) && <p className="sxNotice" role="status">降级：{retrieval.degradedReasons.join('；') || '检索已降级'}</p>}
        {retrieval.error && <p role="alert">检索错误 {retrieval.error.code}：{retrieval.error.message}</p>}
        {retrieval.sufficiency && <p>充分性：{retrieval.sufficiency.level} · 需澄清：{retrieval.sufficiency.requiresClarification ? '是' : '否'}{retrieval.sufficiency.missingFields.length ? ` · 缺失字段：${retrieval.sufficiency.missingFields.join('、')}` : ''}{retrieval.sufficiency.reasons.length ? ` · 说明：${retrieval.sufficiency.reasons.join('；')}` : ''}</p>}
        {retrieval.mode === 'NO_EVIDENCE' && <p>未找到足够依据：保留候选轨迹供核对，不生成引用或条款。</p>}
        {retrieval.sufficiency?.conflicts.map((conflict, index) =>
          <p key={index}>冲突：{conflict.reason}（{conflict.chunkIds.map(shortId).join('、')}）</p>)}
        {retrieval.timingsMs && <div>
          {[['词法 BM25', retrieval.timingsMs.lexicalMs], ['向量检索', retrieval.timingsMs.vectorMs], ['RRF 融合', retrieval.timingsMs.fusionMs], ['重排', retrieval.timingsMs.rerankMs], ['关联扩展', retrieval.timingsMs.expansionMs], ['总耗时', retrieval.timingsMs.totalMs]].map(([label, value]) =>
            <div className="sxRow" key={String(label)}><span>{label}</span><b>{formatDuration(Number(value))}</b><code>ms</code></div>)}
        </div>}
        {retrieval.trace && <>
          {traceSection('BM25 排名', retrieval.trace.bm25)}
          {traceSection('BGE 向量排名', retrieval.trace.vector)}
          {traceSection('RRF 融合排名', retrieval.trace.rrf.map(hit => ({
            rank: hit.rank, chunkId: hit.chunkId, score: hit.rrfScore,
            extra: `BM25 #${hit.bm25Rank ?? '未知'} / 向量 #${hit.vectorRank ?? '未知'}`,
          })))}
          {retrieval.trace.rerank
            ? traceSection('重排排名', retrieval.trace.rerank.map(hit => ({
              rank: hit.rank, chunkId: hit.chunkId, score: hit.score, extra: `RRF #${hit.rrfRank}`,
            })))
            : <details><summary>重排排名 <b>{retrieval.trace.reranked ? '已重排' : '未重排/降级'}</b></summary><p>未返回重排轨迹（重排降级时保留 RRF 顺序与候选）。</p></details>}
        </>}
        <h3>最终引用 <small>{retrieval.evidence.length} 条 · 片段版本已固定</small></h3>
        {retrieval.evidence.length
          ? retrieval.evidence.map((item, index) => <details key={item.chunkId} open={index === 0}>
            <summary>0{index + 1}　{item.title} · {item.section} {item.location} <b>{item.rankSource} #{item.rank}</b></summary>
            <p>{item.excerpt}</p>
            <p>版本 {item.version} · 片段 {shortId(item.chunkId)} · BM25 #{item.bm25Rank ?? '未知'} / 向量 #{item.vectorRank ?? '未知'} / RRF #{item.rrfRank ?? '未知'} · 重排分 {item.rerankScore ?? '未知'} · 耗时 {formatDuration(item.elapsedMs)} · 发布者 {item.publisher}{item.expandedFrom ? ` · 扩展自 ${shortId(item.expandedFrom)}（${item.expansionReason ?? '未知'}）` : ''}</p>
          </details>)
          : <p>无最终证据（无依据、需澄清或检索不可用时不编造引用）。</p>}
      </>}
    </section>}

    {tab === 3 && <section className="sxBox">
      <h3>实验对照 <small>{experiments ? `${experiments.items.length} 个真实实验产物 · 只读，不触发训练` : '正在加载实验产物'}</small></h3>
      {evalLoading && <p role="status">正在加载实验产物…</p>}
      {evalError && <ErrorLine message={evalError} onRetry={() => reloadExperiments(value => value + 1)}/>}
      {experiments && <>
        <div className="sxTabs">{EXPERIMENT_GROUPS.map((group, index) =>
          <button key={group.title} aria-pressed={evalGroup === index} onClick={() => setEvalGroup(index)}>{group.title}</button>)}</div>
        <table><thead><tr>{EXPERIMENT_GROUPS[evalGroup].headers.map(label => <th key={label}>{label}</th>)}</tr></thead>
          <tbody>{evalRows.map(row => <tr key={row.code}>
            <td><code>{row.code}</code>{row.found
              ? <button onClick={() => selectExperiment(row.experimentId)} aria-pressed={selectedExperiment === row.experimentId} title={`查看 ${row.code} 详情`}>{row.name}</button>
              : row.name}</td>
            {row.cells.map((cell, index) => <td key={index}>{cell}</td>)}
          </tr>)}</tbody></table>
        <p>横线代表产物缺失或未提供对应字段；空结果与缺失原因见下方诊断，不以示例成绩填充。</p>
        {experiments.diagnostics.length > 0 && <details>
          <summary>产物诊断 <b>{experiments.diagnostics.length} 条</b></summary>
          {experiments.diagnostics.map((entry, index) => <p key={index}>
            <code>{entry.code}</code>{entry.experimentId ? ` ${entry.experimentId}` : ''}：{entry.message}{entry.path ? `（${entry.path}）` : ''}
          </p>)}
        </details>}
        {!selectedItem && !detailLoading && !detailError && <p>本组暂无实验产物：未找到对应 experiment_run.json。产物生成前不以示例或占位数据代替。</p>}
        {detailLoading && <p role="status">正在加载实验详情…</p>}
        {detailError && <ErrorLine message={detailError} onRetry={() => reloadDetail(value => value + 1)}/>}
        {selectedItem && detail && <>
          <h3>{selectedItem.label} · {selectedItem.name} <small>{selectedItem.experimentId} · 状态 {selectedItem.status} · 版本 {selectedItem.version ?? '未知'} · 种子 {selectedItem.seed ?? '未知'}</small></h3>
          <p>样本分母：{Object.keys(selectedItem.denominators).length
            ? Object.entries(selectedItem.denominators).map(([key, value]) => `${key}=${value}`).join('，')
            : '未知'} · 样品数 {selectedItem.sampleCount ?? '未知'} · 产物 {selectedItem.artifactPath}</p>
          <p>耗时/资源：{formatValue(selectedItem.resources.latency)} · 显存 {formatValue(selectedItem.resources.memory)} · 模型 {formatValue(selectedItem.resources.models)} · 环境 {formatValue(selectedItem.resources.environment)}</p>
          <details><summary>版本配置 <b>{Object.keys(selectedItem.config).length} 项</b></summary>
            <p>{Object.entries(selectedItem.config).map(([key, value]) => <code key={key}>{key}: {formatValue(value)}</code>)}</p></details>
          <details><summary>指标 <b>{Object.keys(selectedItem.metrics).length} 项</b></summary>
            <p>{Object.entries(selectedItem.metrics).map(([key, value]) => <code key={key}>{key}: {formatValue(value)}</code>)}</p></details>
          <h3>反例 <small>{detail.counterexamples.available ? `${detail.counterexamples.total} 条 · 来源 ${detail.counterexamples.source ?? '未知'}` : '无可用反例来源'}</small></h3>
          {!detail.counterexamples.available
            ? <p>未找到反例来源（{detail.counterexamples.reason ?? '缺少 error_cases 或 failures 字段'}）。</p>
            : detail.counterexamples.items.length
              ? detail.counterexamples.items.map((item, index) => <div className="sxChunk" key={`${item.kind}-${item.id ?? index}`}>
                <h3>{item.title}<small>{item.kind}{item.id ? ` · ${item.id}` : ''}{item.note ? ` · ${item.note}` : ''}</small></h3>
                {item.input && <p>输入：{item.input}</p>}
                {item.expected && <p>期望：{item.expected}</p>}
                {item.predicted && <p>预测：{item.predicted}</p>}
              </div>)
              : <p>本实验未列出反例。</p>}
          {detail.counterexamples.available && detail.counterexamples.items.length < detail.counterexamples.total &&
            <button onClick={() => void loadMoreCounterexamples()} disabled={detailMore}>{detailMore ? '加载中…' : '加载更多反例'}</button>}
        </>}
      </>}
    </section>}
  </div></div>
}

function traceSection(title: string, hits: {rank: number; chunkId: string; score: number; extra?: string}[]) {
  return <details>
    <summary>{title} <b>{hits.length} 条</b></summary>
    {hits.length
      ? hits.map(hit => <div className="sxRow" key={`${title}-${hit.rank}-${hit.chunkId}`}>
        <span>#{hit.rank}</span><code>{shortId(hit.chunkId)}</code>
        <b>{formatMetric(hit.score)}{hit.extra ? ` · ${hit.extra}` : ''}</b>
      </div>)
      : <p>无命中记录。</p>}
  </details>
}
