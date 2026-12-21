// 执行错误码到中文可诊断提示的映射，不暴露未知英文原文或凭据。
export type RunErrorInfo = {
  code: string
  title: string
  message: string
  retryable: boolean
}

const RUN_ERRORS: Record<
  string,
  {title: string; message: string; retryable: boolean}
> = {
  DEEPSEEK_NOT_CONFIGURED: {
    title: '模型尚未配置',
    message: '尚未配置 DeepSeek 凭据，请检查后端配置后重试',
    retryable: false,
  },
  DEEPSEEK_AUTH_ERROR: {
    title: '模型凭据异常',
    message: 'DeepSeek 凭据无效或权限不足，请检查配置',
    retryable: false,
  },
  DEEPSEEK_TIMEOUT: {
    title: '模型响应超时',
    message: '模型响应超时，已保留已生成内容，请稍后重试',
    retryable: true,
  },
  DEEPSEEK_RATE_LIMITED: {
    title: '模型请求频繁',
    message: '模型请求过于频繁，请稍后重试',
    retryable: true,
  },
  DEEPSEEK_UNAVAILABLE: {
    title: '模型服务不可用',
    message: '暂时无法连接模型服务，请稍后重试',
    retryable: true,
  },
  INTERRUPTED: {
    title: '执行已中断',
    message: '上次执行因服务中断而结束，请重新发送消息',
    retryable: true,
  },
  NETWORK_ERROR: {
    title: '无法连接服务',
    message: '无法连接本地服务，请确认 RailMind 服务已启动',
    retryable: true,
  },
  STREAM_ERROR: {
    title: '连接中断',
    message: '回复连接中断，请稍后重试',
    retryable: true,
  },
}

function hasChinese(value: string): boolean {
  return /[\u4e00-\u9fff]/.test(value)
}

export function runErrorInfo(
  code?: string | null,
  message?: string | null,
  retryable?: boolean,
): RunErrorInfo {
  const key = typeof code === 'string' && code ? code : 'UNKNOWN'
  const known = RUN_ERRORS[key]
  const ifaceMessage =
    known?.message ??
    (typeof message === 'string' && hasChinese(message)
      ? message
      : '回复生成失败，请稍后重试')
  return {
    code: key,
    title: known?.title ?? '生成失败',
    message: ifaceMessage,
    retryable: retryable ?? known?.retryable ?? true,
  }
}

export function extractRunError(payload: Record<string, unknown>): RunErrorInfo {
  const raw =
    typeof payload.error === 'object' && payload.error !== null
      ? (payload.error as Record<string, unknown>)
      : {}
  return runErrorInfo(
    typeof raw.code === 'string' ? raw.code : null,
    typeof raw.message === 'string' ? raw.message : null,
    typeof raw.retryable === 'boolean' ? raw.retryable : true,
  )
}
