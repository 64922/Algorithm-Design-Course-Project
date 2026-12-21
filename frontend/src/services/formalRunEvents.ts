// 正式执行事件处理与轮次收尾，拆分自 formalRun 以保持单文件规模。
import type {Turn} from './demo'
import type {ActiveRun, FormalRunDeps} from './formalRun'
import {tryParseCanvasUpdatedPayload} from './canvas'
import {parseCitationsSafe, type KnowledgeCitation} from './citations'
import {extractRunError, type RunEvent} from './runs'

export function terminalRunStatus(status: string): boolean {
  return status === 'COMPLETED' || status === 'CANCELLED' || status === 'FAILED'
}

export function updateTurnAt(
  run: ActiveRun,
  update: (turn: Turn) => Turn,
  deps: FormalRunDeps,
): void {
  const index = run.turnIndex
  deps.setTurns(old => old.map((turn, i) => (i === index ? update(turn) : turn)))
}

export function finalizeRunTurn(
  run: ActiveRun,
  kind: 'completed' | 'cancelled' | 'failed',
  deps: FormalRunDeps,
  error?: {title: string; message: string},
): void {
  if (run.terminal) return
  run.terminal = true
  if (deps.getCurrent() === run) deps.setCurrent(null)
  const elapsed = (performance.now() - run.startedAt) / 1000
  updateTurnAt(
    run,
    turn => ({
      ...turn,
      a: turn.a || run.text,
      pendingReply: false,
      assistantMessageId: run.assistantMessageId ?? turn.assistantMessageId,
      ...(run.citations?.length ? {citations: run.citations} : {}),
      stopped: kind === 'cancelled' ? true : undefined,
      error: kind === 'failed' ? error : undefined,
      finished: kind === 'completed' ? turn.steps.length : 0,
      elapsed: Number.isFinite(elapsed) && elapsed >= 0 ? elapsed : undefined,
    }),
    deps,
  )
  deps.endRun()
}

export function handleRunEvent(run: ActiveRun, event: RunEvent, deps: FormalRunDeps): void {
  if (deps.getCurrent() !== run || run.terminal) return
  if (deps.activeKey() !== run.entryKey) return
  const payload = event.payload
  const messageId = typeof payload.message_id === 'string' ? payload.message_id : ''
  const assistantId =
    typeof payload.assistant_message_id === 'string' ? payload.assistant_message_id : ''
  if (assistantId) run.assistantMessageId = assistantId
  if (event.type === 'task.started') {
    const taskId = typeof payload.task_id === 'string' ? payload.task_id : ''
    const display =
      typeof payload.display_text === 'string' && payload.display_text
        ? payload.display_text
        : '生成回复'
    if (taskId && !run.tasks.has(taskId)) {
      const index = run.tasks.size
      run.tasks.set(taskId, index)
      updateTurnAt(run, turn => ({...turn, steps: [...turn.steps, display]}), deps)
      deps.setStep(index)
    } else if (taskId) {
      const index = run.tasks.get(taskId)
      if (index !== undefined) deps.setStep(index)
    }
    return
  }
  if (
    event.type === 'task.completed' ||
    event.type === 'task.cancelled' ||
    event.type === 'task.failed'
  ) {
    const taskId = typeof payload.task_id === 'string' ? payload.task_id : ''
    const index = run.tasks.get(taskId)
    if (index !== undefined) deps.setStep(index + 1)
    return
  }
  if (event.type === 'message.delta') {
    const text = typeof payload.text === 'string' ? payload.text : ''
    if (messageId) run.assistantMessageId = messageId
    if (!text) return
    run.text += text
    updateTurnAt(
      run,
      turn => ({
        ...turn,
        a: turn.a + text,
        pendingReply: false,
        assistantMessageId: messageId || turn.assistantMessageId,
      }),
      deps,
    )
    return
  }
  if (event.type === 'canvas.updated') {
    if (run.stopping || deps.getCurrent() !== run) return
    if (deps.activeKey() !== run.entryKey) return
    const canvas = tryParseCanvasUpdatedPayload(payload)
    if (!canvas) {
      deps.notify('画布更新格式不正确，已忽略')
      return
    }
    deps.applyCanvas?.(canvas, {
      runId: run.runId,
      entryKey: run.entryKey,
      allowNewPlan: true,
    })
    return
  }
  if (event.type === 'message.completed') {
    if (messageId) run.assistantMessageId = messageId
    const citations: KnowledgeCitation[] = parseCitationsSafe(payload.citations)
    if (citations.length) run.citations = citations
    updateTurnAt(
      run,
      turn => ({
        ...turn,
        pendingReply: false,
        assistantMessageId: messageId || turn.assistantMessageId,
        ...(citations.length ? {citations} : {}),
      }),
      deps,
    )
    return
  }
  if (event.type === 'run.completed') {
    finalizeRunTurn(run, 'completed', deps)
    return
  }
  if (event.type === 'run.cancelled') {
    finalizeRunTurn(run, 'cancelled', deps)
    return
  }
  if (event.type === 'run.failed') {
    const info = extractRunError(payload)
    finalizeRunTurn(run, 'failed', deps, {title: info.title, message: info.message})
  }
}
