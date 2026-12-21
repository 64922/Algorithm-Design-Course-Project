import {useRef} from 'react'
import type {Entry} from '../History'
import {
  createConversationForTrip,
  type Conversation,
} from '../services/conversations'
import {getTripDetail} from '../services/trips'
import type {useServerCanvas} from '../services/useServerCanvas'

type Deps = {
  sequence: {current: number}
  serverCanvas: ReturnType<typeof useServerCanvas>
  notice: (message: string) => void
  reset: () => void
  setActive: (key: number) => void
  setHist: (update: (old: Entry[]) => Entry[]) => void
  setMode: (mode: number) => void
  setPage: (page: number) => void
  registerServer?: (key: number, conversation: Conversation) => void
}

// 正式续编只在用户主动选择计划时新建并绑定会话，不自动恢复旧会话规划状态。
export function useResumedTrip(deps: Deps) {
  const resumed = useRef(new Map<number, string>())

  async function resume(planId: string): Promise<void> {
    const detail = await getTripDetail(planId)
    const conversation = await createConversationForTrip(planId, detail.plan.title)
    deps.reset()
    const key = ++deps.sequence.current
    resumed.current.set(key, planId)
    deps.registerServer?.(key, conversation)
    deps.serverCanvas.restoreCanvasView(detail.canvas)
    deps.setActive(key)
    deps.setHist(old => [{
      key,
      title: conversation.title ?? detail.plan.title,
      group: '今天',
      q: '',
      serverId: conversation.id,
      updatedAt: conversation.updatedAt,
    }, ...old])
    deps.setPage(0)
    deps.setMode(1)
    deps.notice(`已载入计划「${detail.plan.title}」`)
  }

  function resumedTripId(key: number): string | null {
    return resumed.current.get(key) ?? null
  }

  return {resume, resumedTripId}
}
