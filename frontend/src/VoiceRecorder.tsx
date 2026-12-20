import {useEffect, useRef, useState} from 'react'
import {Check, RotateCcw, X} from 'lucide-react'
import {
  microphoneErrorMessage,
  transcribeAudio,
  transcriptionErrorMessage,
  type TranscriptionResult,
} from './services/voice'

const BAR_COUNT = 23
type Phase = 'requesting' | 'recording' | 'transcribing' | 'error'

function formatClock(seconds: number): string {
  return [Math.floor(seconds / 60), seconds % 60]
    .map(value => String(value).padStart(2, '0'))
    .join(':')
}

function pickRecorderMimeType(): string | undefined {
  if (
    typeof MediaRecorder === 'undefined' ||
    typeof MediaRecorder.isTypeSupported !== 'function'
  ) {
    return undefined
  }
  const candidates = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/ogg;codecs=opus',
    'audio/mp4',
  ]
  return candidates.find(type => MediaRecorder.isTypeSupported(type))
}

function audioContextConstructor(): typeof AudioContext | undefined {
  if (typeof AudioContext !== 'undefined') return AudioContext
  return (window as unknown as {webkitAudioContext?: typeof AudioContext})
    .webkitAudioContext
}

function unsupportedError(): Error {
  const error = new Error('当前浏览器不支持麦克风录音')
  error.name = 'NotSupportedError'
  return error
}

export function VoiceRecorder({
  onCancel,
  onComplete,
}: {
  onCancel: () => void
  onComplete: (result: TranscriptionResult) => void
}) {
  const [phase, setPhase] = useState<Phase>('requesting')
  const [elapsed, setElapsed] = useState(0)
  const [levels, setLevels] = useState<number[]>(() =>
    Array.from({length: BAR_COUNT}, () => 6),
  )
  const [error, setError] = useState('')
  const mountedRef = useRef(true)
  const streamRef = useRef<MediaStream | null>(null)
  const recorderRef = useRef<MediaRecorder | null>(null)
  const audioContextRef = useRef<AudioContext | null>(null)
  const analyserRef = useRef<AnalyserNode | null>(null)
  const rafRef = useRef<number | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const stopResolveRef = useRef<((blob: Blob | null) => void) | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const startedAtRef = useRef(0)

  function cleanupMedia() {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    const resolve = stopResolveRef.current
    stopResolveRef.current = null
    if (resolve) resolve(null)
    const recorder = recorderRef.current
    recorderRef.current = null
    if (recorder) {
      recorder.ondataavailable = null
      recorder.onstop = null
      recorder.onerror = null
      if (recorder.state !== 'inactive') {
        try {
          recorder.stop()
        } catch {
          // 录制器已不可用，忽略停止异常。
        }
      }
    }
    chunksRef.current = []
    const stream = streamRef.current
    streamRef.current = null
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.stop()
        } catch {
          // 轨道可能已被浏览器释放。
        }
      }
    }
    const context = audioContextRef.current
    audioContextRef.current = null
    analyserRef.current = null
    if (context && context.state !== 'closed') {
      void context.close().catch(() => undefined)
    }
  }

  function startWaveLoop(analyser: AnalyserNode) {
    const buffer = new Uint8Array(analyser.frequencyBinCount)
    const tick = () => {
      if (!mountedRef.current) return
      analyser.getByteFrequencyData(buffer)
      const next = Array.from({length: BAR_COUNT}, (_, index) => {
        const bin = Math.min(
          buffer.length - 1,
          Math.floor((index / BAR_COUNT) * buffer.length),
        )
        const value = buffer[bin] ?? 0
        return 6 + Math.round((value / 255) * 30)
      })
      setLevels(next)
      rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
  }

  async function startRecording() {
    cleanupMedia()
    setError('')
    setElapsed(0)
    setLevels(Array.from({length: BAR_COUNT}, () => 6))
    setPhase('requesting')
    try {
      if (
        !navigator.mediaDevices?.getUserMedia ||
        typeof MediaRecorder === 'undefined'
      ) {
        throw unsupportedError()
      }
      const stream = await navigator.mediaDevices.getUserMedia({audio: true})
      if (!mountedRef.current) {
        for (const track of stream.getTracks()) track.stop()
        return
      }
      streamRef.current = stream
      const mimeType = pickRecorderMimeType()
      const recorder = new MediaRecorder(
        stream,
        mimeType ? {mimeType} : undefined,
      )
      chunksRef.current = []
      recorder.ondataavailable = event => {
        if (event.data && event.data.size > 0) chunksRef.current.push(event.data)
      }
      recorder.onstop = () => {
        const resolve = stopResolveRef.current
        stopResolveRef.current = null
        const chunks = chunksRef.current.slice()
        chunksRef.current = []
        resolve?.(
          new Blob(chunks, {
            type: recorder.mimeType || chunks[0]?.type || 'audio/webm',
          }),
        )
      }
      recorder.onerror = () => {
        cleanupMedia()
        if (!mountedRef.current) return
        setError('录音过程出错，请重新录音；原有文字草稿已保留')
        setPhase('error')
      }
      const ContextCtor = audioContextConstructor()
      if (ContextCtor) {
        const context = new ContextCtor()
        const source = context.createMediaStreamSource(stream)
        const analyser = context.createAnalyser()
        analyser.fftSize = 64
        analyser.smoothingTimeConstant = 0.7
        source.connect(analyser)
        audioContextRef.current = context
        analyserRef.current = analyser
        if (context.state === 'suspended') {
          void context.resume().catch(() => undefined)
        }
        startWaveLoop(analyser)
      }
      recorderRef.current = recorder
      recorder.start()
      startedAtRef.current = performance.now()
      setPhase('recording')
    } catch (caught) {
      cleanupMedia()
      if (!mountedRef.current) return
      setError(microphoneErrorMessage(caught))
      setPhase('error')
    }
  }

  async function stopAndTranscribe() {
    const recorder = recorderRef.current
    if (phase !== 'recording' || !recorder) return
    setPhase('transcribing')
    const blob = await new Promise<Blob | null>(resolve => {
      stopResolveRef.current = resolve
      try {
        recorder.stop()
      } catch {
        stopResolveRef.current = null
        resolve(null)
      }
    })
    cleanupMedia()
    if (!blob || !mountedRef.current) return
    if (blob.size === 0) {
      setError('没有录到音频内容，请重新录音；原有文字草稿已保留')
      setPhase('error')
      return
    }
    const controller = new AbortController()
    abortRef.current = controller
    try {
      const result = await transcribeAudio(blob, {signal: controller.signal})
      if (!mountedRef.current || controller.signal.aborted) return
      abortRef.current = null
      if (!result.text.trim()) {
        setError('未识别到有效语音，请重新录音；原有文字草稿已保留')
        setPhase('error')
        return
      }
      onComplete(result)
    } catch (caught) {
      if (controller.signal.aborted) return
      abortRef.current = null
      if (!mountedRef.current) return
      const name =
        typeof caught === 'object' && caught !== null && 'name' in caught
          ? String((caught as {name?: unknown}).name ?? '')
          : ''
      if (name === 'AbortError') return
      setError(transcriptionErrorMessage(caught))
      setPhase('error')
    }
  }

  function cancel() {
    const controller = abortRef.current
    abortRef.current = null
    controller?.abort()
    cleanupMedia()
    onCancel()
  }

  useEffect(() => {
    mountedRef.current = true
    void startRecording()
    return () => {
      mountedRef.current = false
      abortRef.current?.abort()
      abortRef.current = null
      cleanupMedia()
    }
  }, [])

  useEffect(() => {
    if (phase !== 'recording') return
    const timer = window.setInterval(() => {
      setElapsed(
        Math.max(0, Math.floor((performance.now() - startedAtRef.current) / 1000)),
      )
    }, 200)
    return () => window.clearInterval(timer)
  }, [phase])

  const bars = (live: boolean) => (
    <div aria-hidden className={live ? 'wave live' : 'wave'}>
      {levels.map((height, index) => (
        <i
          key={index}
          data-level={height}
          style={
            live
              ? {height: `${height}px`}
              : {height: `${10 + ((index * 17) % 27)}px`}
          }
        />
      ))}
    </div>
  )

  return (
    <div className="voice">
      {phase === 'error' ? (
        <>
          <span role="alert" className="voiceError">
            {error}
          </span>
          <button
            aria-label="重试录音"
            title="重试录音"
            onClick={() => void startRecording()}
          >
            <RotateCcw />
          </button>
          <button aria-label="取消听写" title="取消听写" onClick={cancel}>
            <X />
          </button>
        </>
      ) : phase === 'recording' ? (
        <>
          <span>语音听写　{formatClock(elapsed)}</span>
          {bars(true)}
          <button aria-label="取消听写" title="取消听写" onClick={cancel}>
            <X />
          </button>
          <button
            aria-label="停止录音并转写"
            title="停止录音并转写"
            className="send"
            onClick={() => void stopAndTranscribe()}
          >
            <Check />
          </button>
        </>
      ) : phase === 'transcribing' ? (
        <>
          <span>正在转写…</span>
          {bars(true)}
          <button aria-label="取消听写" title="取消听写" onClick={cancel}>
            <X />
          </button>
        </>
      ) : (
        <>
          <span>正在请求麦克风权限…</span>
          {bars(false)}
          <button aria-label="取消听写" title="取消听写" onClick={cancel}>
            <X />
          </button>
        </>
      )}
    </div>
  )
}
