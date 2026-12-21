import {useCallback, useEffect, useRef, useState, type MutableRefObject} from 'react'

export type CompareInterpreter = (text: string) => boolean

export function useServerCompareView(resetKey?: unknown) {
  const [width, setWidth] = useState(64)
  const [wide, setWide] = useState(false)
  const [detail, setDetail] = useState(true)
  const [score, setScore] = useState(false)
  const [mix, setMix] = useState<number[]>([])
  const [locks, setLocks] = useState<number[]>([])
  const interpreterRef: MutableRefObject<CompareInterpreter | null> = useRef(null)

  const resize = useCallback((value: number) => {
    setWidth(Math.min(70, Math.max(50, value)))
  }, [])
  const clearSelection = useCallback(() => {
    setMix([])
    setLocks([])
  }, [])
  const reset = useCallback(() => {
    setWidth(64)
    setWide(false)
    setDetail(true)
    setScore(false)
    setMix([])
    setLocks([])
  }, [])
  useEffect(() => {
    reset()
  }, [resetKey, reset])

  return {
    width, resize, wide, setWide, detail, setDetail, score, setScore,
    mix, setMix, locks, setLocks, clearSelection, reset, interpreterRef,
  }
}

export type ServerCompareView = ReturnType<typeof useServerCompareView>
