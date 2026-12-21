// 分支版本/重试提交时的轮次视图状态构造（保留逻辑提交元数据用于丢失响应重试）。
import type {Turn} from './demo'

export function clearedRetryTurn(turn: Turn): Turn {
  return {
    ...turn,
    a: '',
    steps: [],
    pendingReply: false,
    error: undefined,
    stopped: undefined,
    finished: undefined,
    elapsed: undefined,
    citations: undefined,
    assistantMessageId: undefined,
    runId: undefined,
    userMessageId: undefined,
    vote: undefined,
  }
}

export function branchVersionTurn(
  old: Turn,
  q: string,
  action: 'edit' | 'retry' | 'regenerate',
  target: string,
): Turn {
  const oldCount = old.versions?.length ?? 1
  const content = q.trim()
  return {
    q: action === 'edit' ? content : old.q,
    a: '',
    steps: [],
    versions: Array.from({length: oldCount + 1}, () => undefined),
    position: oldCount,
    turnId: old.turnId ?? target,
    branchTarget: target,
    branchAction: action,
    branchContent: action === 'edit' ? content : undefined,
  }
}

export function inPlaceRetryTurn(turn: Turn, raw: string): Turn {
  return {
    ...clearedRetryTurn(turn),
    q: raw,
    turnId: undefined,
    versions: undefined,
    position: undefined,
    canvas: undefined,
    branchTarget: undefined,
    branchAction: undefined,
    branchContent: undefined,
  }
}
