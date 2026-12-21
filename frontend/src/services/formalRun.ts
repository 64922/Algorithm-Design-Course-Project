// 正式对话流控制：真实事件驱动 Turn 状态、停止、重同步与失败诊断。
import type {VersionAction, VersionSubmission} from './branches'
import {parseCitationsSafe, type KnowledgeCitation} from './citations'
import {
  ApiError,
  type ConversationMessage,
  type FetchLike,
  type MessageSource,
  type MessageSubmission,
} from './conversations'
import type {Turn} from './demo'
import {
  cancelRun,
  extractRunError,
  getRun,
  runErrorInfo,
  streamRunEvents,
  type RunEvent,
  type RunSnapshot,
} from './runs'

export type BranchRequest = {
  targetMessageId: string
  action: 'edit' | 'regenerate' | 'retry'
  content?: string
}

export type ActiveRun = {
  runId: string
  entryKey: number
  turnIndex: number
  controller: AbortController
  stopping: boolean
  terminal: boolean
  text: string
  tasks: Map<string, number>
  lastEventId?: string
  needsReconcile: boolean
  assistantMessageId?: string
  citations?: KnowledgeCitation[]
  startedAt: number
  source: MessageSource
  canvas?: Record<string, unknown> | null
  branchRequest?: BranchRequest
  writeGuard?: boolean
}

export type FormalRunDeps = {
  getCurrent: () => ActiveRun | null
  setCurrent: (run: ActiveRun | null) => void
  setTurns: (update: (turns: Turn[]) => Turn[]) => void
  setStep: (value: number) => void
  endRun: () => void
  submitMessage: (
    entryKey: number,
    content: string,
    source?: MessageSource,
    canvas?: Record<string, unknown> | null,
    writeGuard?: boolean,
  ) => Promise<MessageSubmission>
  submitVersion?: (
    entryKey: number,
    targetMessageId: string,
    input: {
      action: VersionAction
      content?: string
      source: MessageSource
      canvas?: Record<string, unknown> | null
    },
  ) => Promise<VersionSubmission>
  loadMessages: (entryKey: number) => Promise<ConversationMessage[]>
  refreshPlan?: (entryKey: number) => Promise<void>
  notify: (message: string) => void
  activeKey: () => number
  fetchImpl?: FetchLike
}

function terminalRunStatus(status: string): boolean {
  return status === 'COMPLETED' || status === 'CANCELLED' || status === 'FAILED'
}

export function createActiveRun(
  entryKey: number,
  turnIndex: number,
  source: MessageSource = 'text',
  options: {
    canvas?: Record<string, unknown> | null
    branchRequest?: BranchRequest
    writeGuard?: boolean
  } = {},
): ActiveRun {
  return {
    runId: '',
    entryKey,
    turnIndex,
    controller: new AbortController(),
    stopping: false,
    terminal: false,
    text: '',
    tasks: new Map(),
    needsReconcile: false,
    startedAt: performance.now(),
    source,
    canvas: options.canvas,
    branchRequest: options.branchRequest,
    writeGuard: options.writeGuard,
  }
}

function versionPlaceholders(count: number): Turn['versions'] {
  if (count <= 1) return undefined
  return Array.from({length: count}, () => undefined)
}

function updateTurnAt(
  run: ActiveRun,
  update: (turn: Turn) => Turn,
  deps: FormalRunDeps,
): void {
  const index = run.turnIndex
  deps.setTurns(old => old.map((turn, i) => (i === index ? update(turn) : turn)))
}

async function reconcilePersistedText(
  run: ActiveRun,
  deps: FormalRunDeps,
  assistantId?: string,
): Promise<void> {
  if (!assistantId) return
  try {
    const messages = await deps.loadMessages(run.entryKey)
    const message = messages.find(item => item.id === assistantId)
    if (!message || deps.activeKey() !== run.entryKey) return
    run.text = message.content
    const citations = parseCitationsSafe(message.citations)
    if (citations.length) run.citations = citations
    updateTurnAt(
      run,
      turn => ({
        ...turn,
        a: message.content,
        ...(citations.length ? {citations} : {}),
      }),
      deps,
    )
  } catch {
    // 快照重同步时保留已流式展示的文本。
  }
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

function finalizeFromSnapshot(
  run: ActiveRun,
  snapshot: RunSnapshot,
  deps: FormalRunDeps,
): void {
  if (snapshot.status === 'COMPLETED') finalizeRunTurn(run, 'completed', deps)
  else if (snapshot.status === 'CANCELLED') finalizeRunTurn(run, 'cancelled', deps)
  else {
    const info = runErrorInfo(snapshot.errorCode)
    finalizeRunTurn(run, 'failed', deps, {title: info.title, message: info.message})
  }
}

export function handleRunEvent(run: ActiveRun, event: RunEvent, deps: FormalRunDeps): void {
  if (deps.getCurrent() !== run || run.terminal) return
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
  if (event.type === 'message.completed') {
    if (messageId) run.assistantMessageId = messageId
    const citations = parseCitationsSafe(payload.citations)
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

export async function requestCancel(run: ActiveRun, deps: FormalRunDeps): Promise<void> {
  if (!run.runId) return
  try {
    const result = await cancelRun(run.runId, deps.fetchImpl)
    if (deps.getCurrent() !== run || run.terminal) return
    if (result.status === 'CANCELLED') {
      const snapshot = await getRun(run.runId, deps.fetchImpl).catch(() => null)
      if (deps.getCurrent() !== run || run.terminal) return
      const assistantId = snapshot?.assistantMessageId ?? run.assistantMessageId
      if (assistantId) await reconcilePersistedText(run, deps, assistantId)
      if (deps.getCurrent() !== run || run.terminal) return
      run.controller.abort()
      finalizeRunTurn(run, 'cancelled', deps)
      return
    }
    const snapshot = await getRun(run.runId, deps.fetchImpl).catch(() => null)
    if (!snapshot || deps.getCurrent() !== run || run.terminal) return
    if (!terminalRunStatus(snapshot.status)) return
    const assistantId = snapshot.assistantMessageId ?? run.assistantMessageId
    if (assistantId) await reconcilePersistedText(run, deps, assistantId)
    if (deps.getCurrent() !== run || run.terminal) return
    run.controller.abort()
    finalizeFromSnapshot(run, snapshot, deps)
  } catch (error) {
    if (deps.getCurrent() !== run || run.terminal) return
    run.stopping = false
    deps.notify(
      '停止失败：' +
        (error instanceof Error && error.message ? error.message : '请稍后重试'),
    )
  }
}

export async function followFormalRun(run: ActiveRun, deps: FormalRunDeps): Promise<void> {
  let cursor = run.lastEventId
  let resyncs = 0
  while (deps.getCurrent() === run && !run.terminal) {
    let outcome
    try {
      outcome = await streamRunEvents(run.runId, {
        fetchImpl: deps.fetchImpl,
        lastEventId: cursor,
        signal: run.controller.signal,
        onEvent: event => handleRunEvent(run, event, deps),
      })
    } catch (error) {
      if (
        run.controller.signal.aborted ||
        run.terminal ||
        deps.getCurrent() !== run
      ) {
        return
      }
      throw error
    }
    cursor = outcome.lastEventId
    run.lastEventId = cursor
    if (outcome.type === 'terminal') {
      if (run.stopping || run.needsReconcile) {
        const snapshot = await getRun(run.runId, deps.fetchImpl).catch(() => null)
        const assistantId = snapshot?.assistantMessageId ?? run.assistantMessageId
        if (assistantId) {
          await reconcilePersistedText(run, deps, assistantId)
        }
      }
      break
    }
    if (outcome.type === 'resync') {
      resyncs += 1
      if (resyncs > 3) {
        throw new ApiError(
          '事件流多次要求重新同步，请稍后重试',
          0,
          'STREAM_ERROR',
          true,
        )
      }
      const snapshot = await getRun(run.runId, deps.fetchImpl)
      if (deps.getCurrent() !== run || run.terminal) return
      let persisted: ConversationMessage[] | null
      try {
        persisted = await deps.loadMessages(run.entryKey)
      } catch {
        persisted = null
      }
      if (deps.getCurrent() !== run || run.terminal) return
      if (persisted && snapshot.assistantMessageId) {
        const message = persisted.find(item => item.id === snapshot.assistantMessageId)
        if (message) {
          run.text = message.content
          const citations = parseCitationsSafe(message.citations)
          if (citations.length) run.citations = citations
          updateTurnAt(
            run,
            turn => ({
              ...turn,
              a: message.content,
              ...(citations.length ? {citations} : {}),
            }),
            deps,
          )
        }
      }
      if (deps.refreshPlan) {
        await deps.refreshPlan(run.entryKey)
      }
      if (deps.getCurrent() !== run || run.terminal) return
      if (terminalRunStatus(snapshot.status)) {
        finalizeFromSnapshot(run, snapshot, deps)
        break
      }
      run.needsReconcile = true
      cursor = `${run.runId}:${snapshot.lastSequence}`
      continue
    }
    if (run.controller.signal.aborted || run.terminal) break
    const snapshot = await getRun(run.runId, deps.fetchImpl)
    if (deps.getCurrent() !== run || run.terminal) return
    if (snapshot.assistantMessageId) {
      await reconcilePersistedText(run, deps, snapshot.assistantMessageId)
    }
    if (deps.getCurrent() !== run || run.terminal) return
    if (terminalRunStatus(snapshot.status)) finalizeFromSnapshot(run, snapshot, deps)
    else {
      finalizeRunTurn(run, 'failed', deps, {
        title: '连接中断',
        message: '与本地服务的连接中断，请稍后重试',
      })
    }
    break
  }
}

export async function startFormalRun(
  run: ActiveRun,
  question: string,
  deps: FormalRunDeps,
): Promise<void> {
  try {
    if (run.branchRequest) {
      if (!deps.submitVersion) {
        throw new ApiError('当前版本暂时无法提交，请稍后重试', 0, 'VERSION_UNAVAILABLE', true)
      }
      const branch = run.branchRequest
      const action = branch.action.toUpperCase() as VersionAction
      const submission = await deps.submitVersion(
        run.entryKey,
        branch.targetMessageId,
        {
          action,
          content: branch.content,
          source: run.source,
          canvas: run.canvas,
        },
      )
      if (deps.getCurrent() !== run || run.terminal) return
      run.runId = submission.runId
      deps.setTurns(old =>
        old.map((turn, index) =>
          index === run.turnIndex
            ? {
                ...turn,
                userMessageId: submission.messageId,
                runId: submission.runId,
                turnId: submission.turnId,
                position: submission.versionPosition,
                versions: versionPlaceholders(submission.versionCount),
              }
            : turn,
        ),
      )
    } else {
      const submission = await deps.submitMessage(
        run.entryKey,
        question,
        run.source,
        run.canvas,
        run.writeGuard,
      )
      if (deps.getCurrent() !== run || run.terminal) return
      run.runId = submission.runId
      deps.setTurns(old =>
        old.map((turn, index) =>
          index === run.turnIndex
            ? {
                ...turn,
                userMessageId: submission.messageId,
                runId: submission.runId,
              }
            : turn,
        ),
      )
    }
    if (run.stopping) {
      await requestCancel(run, deps)
      return
    }
    await followFormalRun(run, deps)
  } catch (error) {
    if (deps.getCurrent() !== run || run.terminal) return
    if (error instanceof ApiError) {
      const info = runErrorInfo(error.code, error.message, error.retryable)
      finalizeRunTurn(run, 'failed', deps, {title: info.title, message: info.message})
    } else {
      const message =
        error instanceof Error && error.message && /[\u4e00-\u9fff]/.test(error.message)
          ? error.message
          : '消息发送失败，请稍后重试'
      finalizeRunTurn(run, 'failed', deps, {title: '发送失败', message})
    }
  }
}
