import {useCallback, useState} from 'react'

export function useServerCompareView() {
  const [width, setWidth] = useState(64)
  const [wide, setWide] = useState(false)
  const [detail, setDetail] = useState(true)
  const [score, setScore] = useState(false)
  const [mix, setMix] = useState<number[]>([])
  const [locks, setLocks] = useState<number[]>([])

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

  return {
    width, resize, wide, setWide, detail, setDetail, score, setScore,
    mix, setMix, locks, setLocks, clearSelection, reset,
  }
}

export type ServerCompareView = ReturnType<typeof useServerCompareView>
