import {useCallback, useRef, useState} from 'react'
import {
  CanvasRevisionGate,
  getConversationCanvas,
  getTrip,
  type CanvasAcceptOptions,
  type CanvasData,
} from './canvas'

export type ApplyCanvasMeta = CanvasAcceptOptions & {
  runId?: string
  entryKey?: number
}

export function useServerCanvas(onApplied?: (canvas: CanvasData) => void) {
  const [canvas, setCanvas] = useState<CanvasData | null>(null)
  const canvasRef = useRef<CanvasData | null>(null)
  const gateRef = useRef(new CanvasRevisionGate())
  const syncToken = useRef(0)
  const onAppliedRef = useRef(onApplied)
  onAppliedRef.current = onApplied

  const setView = useCallback((next: CanvasData | null) => {
    canvasRef.current = next
    setCanvas(next)
  }, [])

  const applyCanvas = useCallback(
    (next: CanvasData, options: ApplyCanvasMeta = {}): boolean => {
      if (!gateRef.current.accept(next, options)) return false
      syncToken.current += 1
      setView(next)
      onAppliedRef.current?.(next)
      return true
    },
    [setView],
  )

  const restoreCanvasView = useCallback(
    (next: CanvasData | null | undefined) => {
      if (next === undefined) return
      syncToken.current += 1
      if (next === null) {
        setView(null)
        return
      }
      gateRef.current.note(next, {makeCurrent: true})
      setView(next)
    },
    [setView],
  )

  const clearCanvas = useCallback(() => {
    syncToken.current += 1
    gateRef.current.clear()
    setView(null)
  }, [setView])

  const resyncCanvas = useCallback(
    async (conversationId: string, options: CanvasAcceptOptions = {}) => {
      const token = ++syncToken.current
      const applyRestored = (next: CanvasData) => {
        if (!gateRef.current.accept(next, options)) return
        setView(next)
        onAppliedRef.current?.(next)
      }
      try {
        const state = await getConversationCanvas(conversationId)
        if (token !== syncToken.current) return
        if (state.canvas) applyRestored(state.canvas)
        const planId = state.activePlan?.tripId ?? state.canvas?.planId
        if (!planId) return
        const detail = await getTrip(planId)
        if (token !== syncToken.current) return
        if (detail.canvas) applyRestored(detail.canvas)
      } catch {
        // 恢复失败保留当前画布，下次刷新或重连再试。
      }
    },
    [setView],
  )

  const snapshot = useCallback(() => ({
    serverCanvas: canvasRef.current,
    serverRevision: canvasRef.current?.revision ?? 0,
  }), [])

  const maxRevision = useCallback(
    (planId: string) => gateRef.current.maxRevision(planId),
    [],
  )

  const currentPlan = useCallback(() => gateRef.current.currentPlan(), [])

  return {
    canvas,
    canvasRef,
    applyCanvas,
    restoreCanvasView,
    clearCanvas,
    resyncCanvas,
    snapshot,
    maxRevision,
    currentPlan,
  }
}
