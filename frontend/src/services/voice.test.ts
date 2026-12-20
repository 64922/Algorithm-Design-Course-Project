import {describe, expect, it} from 'vitest'
import {ApiError, postConversationMessage, type FetchLike} from './conversations'
import {createActiveRun, startFormalRun, type FormalRunDeps} from './formalRun'
import {
  appendTranscript,
  degradedNotice,
  microphoneErrorMessage,
  sourceAfterEdit,
  sourceAfterSend,
  sourceAfterTranscription,
  toTranscriptionResult,
  transcribeAudio,
  transcriptionErrorMessage,
} from './voice'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

describe('语音转写服务适配', () => {
  it('转换转写响应字段并拒绝非法结构', () => {
    const result = toTranscriptionResult({
      text: '两个人从武汉去上海',
      language: 'zh',
      duration_seconds: 4.95,
      model: 'faster-whisper-small',
      device: 'cpu',
      degraded: true,
      degraded_reason: '未检测到可用的 CUDA GPU，当前已降级到 CPU 转写',
    })
    expect(result).toEqual({
      text: '两个人从武汉去上海',
      language: 'zh',
      durationSeconds: 4.95,
      model: 'faster-whisper-small',
      device: 'cpu',
      degraded: true,
      degradedReason: '未检测到可用的 CUDA GPU，当前已降级到 CPU 转写',
    })
    expect(
      toTranscriptionResult({
        text: '你好',
        language: null,
        duration_seconds: null,
        model: null,
        device: null,
        degraded: false,
        degraded_reason: null,
      }).language,
    ).toBeNull()
    expect(() => toTranscriptionResult({text: 123})).toThrow(ApiError)
    expect(() =>
      toTranscriptionResult({
        text: '你好',
        language: 'zh',
        duration_seconds: 1,
        model: 'm',
        device: 'tpu',
        degraded: false,
        degraded_reason: null,
      }),
    ).toThrow(ApiError)
  })

  it('以 multipart 字段 file 上传录音并支持 AbortSignal', async () => {
    const calls: Array<{url: string; init?: RequestInit}> = []
    const fetchImpl: FetchLike = async (url, init) => {
      calls.push({url, init})
      return jsonResponse({
        text: '语音转写结果',
        language: 'zh',
        duration_seconds: 2.5,
        model: 'faster-whisper-small',
        device: 'cuda',
        degraded: false,
        degraded_reason: null,
      })
    }
    const controller = new AbortController()
    const result = await transcribeAudio(
      new Blob(['audio-bytes'], {type: 'audio/webm'}),
      {signal: controller.signal, fetchImpl},
    )
    expect(result.text).toBe('语音转写结果')
    expect(result.degraded).toBe(false)
    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe('/api/audio/transcriptions')
    expect(calls[0].init?.method).toBe('POST')
    expect(calls[0].init?.signal).toBe(controller.signal)
    expect(calls[0].init?.headers).toBeUndefined()
    const form = calls[0].init?.body as FormData
    const file = form.get('file') as File
    expect(file).toBeTruthy()
    expect(file.name).toBe('recording.webm')
    expect(file.type).toBe('audio/webm')
  })

  it('网络失败与后端错误映射为中文可操作提示', async () => {
    const network: FetchLike = async () => {
      throw new TypeError('fetch failed')
    }
    await expect(transcribeAudio(new Blob(['x']), {fetchImpl: network})).rejects.toThrow(
      '无法连接本地语音服务',
    )
    const missingModel: FetchLike = async () =>
      jsonResponse(
        {
          error: {
            code: 'SPEECH_MODEL_MISSING',
            message: '本地语音模型尚未安装',
            retryable: false,
            request_id: 'req-1',
          },
        },
        503,
      )
    try {
      await transcribeAudio(new Blob(['x']), {fetchImpl: missingModel})
      throw new Error('expected rejection')
    } catch (error) {
      const message = transcriptionErrorMessage(error)
      expect(message).toContain('语音模型')
      expect(message).toContain('原有文字草稿已保留')
    }
    expect(
      transcriptionErrorMessage(
        new ApiError('音频内容无效或已损坏', 422, 'AUDIO_INVALID', false, 'req-2'),
      ),
    ).toContain('草稿')
    expect(
      transcriptionErrorMessage(
        new ApiError('语音转写失败', 503, 'SPEECH_TRANSCRIPTION_FAILED', true, 'req-3'),
      ),
    ).toContain('请稍后重试')
    expect(
      transcriptionErrorMessage(new ApiError('音频内容为空', 422, 'AUDIO_EMPTY', false)),
    ).toContain('重新录音')
  })

  it('将麦克风异常映射为中文提示', () => {
    const denied = new Error('denied')
    denied.name = 'NotAllowedError'
    expect(microphoneErrorMessage(denied)).toContain('权限被拒绝')
    expect(microphoneErrorMessage(denied)).toContain('草稿')
    const missing = new Error('missing')
    missing.name = 'NotFoundError'
    expect(microphoneErrorMessage(missing)).toContain('未检测到可用的麦克风')
    const busy = new Error('busy')
    busy.name = 'NotReadableError'
    expect(microphoneErrorMessage(busy)).toContain('占用')
    const unsupported = new Error('unsupported')
    unsupported.name = 'NotSupportedError'
    expect(microphoneErrorMessage(unsupported)).toContain('不支持')
    expect(microphoneErrorMessage(new Error('weird'))).toContain('原有文字草稿已保留')
  })

  it('追加转写草稿、来源标记与降级提示', () => {
    expect(appendTranscript('原草稿：', '两个人从武汉去上海')).toBe(
      '原草稿：两个人从武汉去上海',
    )
    expect(sourceAfterTranscription()).toBe('voice')
    expect(sourceAfterEdit('voice', '修改后的文字')).toBe('voice')
    expect(sourceAfterEdit('voice', '   ')).toBe('text')
    expect(sourceAfterSend()).toBe('text')
    expect(
      degradedNotice({
        degraded: true,
        degradedReason: '未检测到可用的 CUDA GPU，当前已降级到 CPU 转写',
      }),
    ).toContain('当前已降级到 CPU 转写')
    expect(degradedNotice({degraded: false, degradedReason: null})).toBeNull()
  })

  it('消息提交携带 source 并在正式执行中传递语音来源', async () => {
    const bodies: Array<Record<string, unknown>> = []
    const fetchImpl: FetchLike = async (_url, init) => {
      bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>)
      return jsonResponse(
        {
          message_id: '11111111-1111-1111-1111-111111111111',
          run_id: '22222222-2222-2222-2222-222222222222',
          status: 'PENDING',
        },
        202,
      )
    }
    await postConversationMessage(
      'c1',
      {clientMessageId: 'm1', content: '语音内容', source: 'voice'},
      fetchImpl,
    )
    expect(bodies[0]).toEqual({
      client_message_id: 'm1',
      content: '语音内容',
      source: 'voice',
    })

    const sources: Array<string | undefined> = []
    const run = createActiveRun(1, 0, 'voice')
    expect(createActiveRun(1, 0).source).toBe('text')
    const deps: FormalRunDeps = {
      getCurrent: () => run,
      setCurrent: () => undefined,
      setTurns: () => undefined,
      setStep: () => undefined,
      endRun: () => undefined,
      submitMessage: async (_key, _content, source) => {
        sources.push(source)
        throw new ApiError('无法连接本地服务', 0, 'NETWORK_ERROR', true)
      },
      loadMessages: async () => [],
      notify: () => undefined,
      activeKey: () => 1,
    }
    await startFormalRun(run, '语音内容', deps)
    expect(sources).toEqual(['voice'])
  })
})
