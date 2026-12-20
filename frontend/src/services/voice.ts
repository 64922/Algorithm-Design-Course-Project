// 本地语音转写 REST 适配、错误映射与草稿来源纯函数。
import {
  ApiError,
  responseError,
  type FetchLike,
  type MessageSource,
} from './conversations'

export type TranscriptionResult = {
  text: string
  language: string | null
  durationSeconds: number | null
  model: string | null
  device: 'cuda' | 'cpu' | null
  degraded: boolean
  degradedReason: string | null
}

type JsonObject = Record<string, unknown>

function asObject(value: unknown): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ApiError('服务返回数据格式不正确，请稍后重试', 0, 'INVALID_RESPONSE', true)
  }
  return value as JsonObject
}

function asString(value: unknown, label: string): string {
  if (typeof value !== 'string') {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

function asNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return asString(value, label)
}

function asNullableNumber(value: unknown, label: string): number | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

function asNullableDevice(value: unknown): 'cuda' | 'cpu' | null {
  if (value === null || value === undefined) return null
  if (value === 'cuda' || value === 'cpu') return value
  throw new ApiError('服务返回字段 device 格式不正确', 0, 'INVALID_RESPONSE', true)
}

function asBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

export function toTranscriptionResult(value: unknown): TranscriptionResult {
  const raw = asObject(value)
  return {
    text: asString(raw.text, 'text'),
    language: asNullableString(raw.language, 'language'),
    durationSeconds: asNullableNumber(raw.duration_seconds, 'duration_seconds'),
    model: asNullableString(raw.model, 'model'),
    device: asNullableDevice(raw.device),
    degraded: asBoolean(raw.degraded, 'degraded'),
    degradedReason: asNullableString(raw.degraded_reason, 'degraded_reason'),
  }
}

function parseJson(text: string): unknown {
  if (!text) return undefined
  try {
    return JSON.parse(text) as unknown
  } catch {
    return undefined
  }
}

function errorName(error: unknown): string {
  if (typeof error !== 'object' || error === null || !('name' in error)) return ''
  const name = (error as {name?: unknown}).name
  return typeof name === 'string' ? name : ''
}

function isAbortError(error: unknown): boolean {
  return errorName(error) === 'AbortError'
}

function filenameForMime(type: string): string {
  const mime = type.split(';', 1)[0].trim().toLowerCase()
  if (mime === 'audio/wav' || mime === 'audio/x-wav') return 'recording.wav'
  if (mime === 'audio/ogg') return 'recording.ogg'
  if (mime === 'audio/mp4') return 'recording.mp4'
  if (mime === 'audio/mpeg') return 'recording.mp3'
  if (mime === 'audio/flac') return 'recording.flac'
  return 'recording.webm'
}

export async function transcribeAudio(
  blob: Blob,
  options: {signal?: AbortSignal; fetchImpl?: FetchLike} = {},
): Promise<TranscriptionResult> {
  const fetcher: FetchLike =
    options.fetchImpl ?? ((input, init) => fetch(input, init))
  const form = new FormData()
  form.append('file', blob, filenameForMime(blob.type))
  const init: RequestInit = {method: 'POST', body: form}
  if (options.signal) init.signal = options.signal
  let response: Response
  try {
    response = await fetcher('/api/audio/transcriptions', init)
  } catch (error) {
    if (isAbortError(error)) throw error
    throw new ApiError(
      '无法连接本地语音服务，请确认 RailMind 服务已启动后重试',
      0,
      'NETWORK_ERROR',
      true,
    )
  }
  const data = parseJson(await response.text())
  if (!response.ok) throw responseError(response, data)
  return toTranscriptionResult(data)
}

const TRANSCRIPTION_ERROR_MESSAGES: Record<string, string> = {
  AUDIO_EMPTY: '没有录到声音，请重新录音；原有文字草稿已保留',
  AUDIO_TOO_LARGE: '录音过长（超过 25MB），请缩短后重试；原有文字草稿已保留',
  AUDIO_TYPE_UNSUPPORTED:
    '当前浏览器录制的音频格式不受支持，请更换浏览器后重试；原有文字草稿已保留',
  AUDIO_INVALID: '录音音频无效或已损坏，请重新录音；原有文字草稿已保留',
  AUDIO_MISSING: '未收到录音文件，请重新录音；原有文字草稿已保留',
  SPEECH_MODEL_MISSING:
    '本地语音模型尚未安装，请先按文档安装语音模型后重试；原有文字草稿已保留',
  SPEECH_MODEL_UNAVAILABLE:
    '本地语音模型无法加载，请修复模型文件后重试；原有文字草稿已保留',
  SPEECH_TRANSCRIPTION_FAILED:
    '语音转写失败，请稍后重试；原有文字草稿已保留',
}

export function transcriptionErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const mapped = TRANSCRIPTION_ERROR_MESSAGES[error.code]
    if (mapped) return mapped
    if (error.code === 'NETWORK_ERROR') {
      return '无法连接本地语音服务，请确认 RailMind 服务已启动后重试；原有文字草稿已保留'
    }
    const message = error.message || '语音转写失败，请稍后重试'
    if (!/[\u4e00-\u9fff]/.test(message)) {
      return '语音转写失败，请稍后重试；原有文字草稿已保留'
    }
    return message.includes('草稿') ? message : `${message}；原有文字草稿已保留`
  }
  if (error instanceof Error && /[\u4e00-\u9fff]/.test(error.message)) {
    return error.message
  }
  return '语音转写失败，请稍后重试；原有文字草稿已保留'
}

export function microphoneErrorMessage(error: unknown): string {
  switch (errorName(error)) {
    case 'NotAllowedError':
    case 'SecurityError':
    case 'PermissionDeniedError':
      return '麦克风权限被拒绝，请在浏览器地址栏允许麦克风访问后重试；原有文字草稿已保留'
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return '未检测到可用的麦克风设备，请检查设备连接后重试；原有文字草稿已保留'
    case 'NotReadableError':
    case 'TrackStartError':
      return '麦克风暂时不可用，请关闭占用麦克风的程序后重试；原有文字草稿已保留'
    case 'NotSupportedError':
    case 'UnsupportedError':
      return '当前浏览器不支持麦克风录音，请使用最新版桌面浏览器；原有文字草稿已保留'
    case 'AbortError':
      return '麦克风启动被中断，请重试；原有文字草稿已保留'
    default:
      return '无法启动麦克风录音，请检查浏览器麦克风权限后重试；原有文字草稿已保留'
  }
}

export function appendTranscript(draft: string, transcript: string): string {
  return draft + transcript
}

export function sourceAfterTranscription(): MessageSource {
  return 'voice'
}

export function sourceAfterEdit(previous: MessageSource, value: string): MessageSource {
  return value.trim() === '' ? 'text' : previous
}

export function sourceAfterSend(): MessageSource {
  return 'text'
}

export function degradedNotice(result: {
  degraded: boolean
  degradedReason: string | null
}): string | null {
  if (!result.degraded) return null
  return result.degradedReason
    ? `当前已降级到 CPU 转写（${result.degradedReason}）`
    : '当前已降级到 CPU 转写'
}
