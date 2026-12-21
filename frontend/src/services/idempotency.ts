// 提交幂等键生命周期：同一逻辑消息在响应丢失后重试复用同一 client_message_id。
import {newClientMessageId} from './conversations'

export type SubmissionOutcome = 'success' | 'conflict' | 'retryable'

export class SubmissionIdempotency {
  private readonly keys = new Map<string, string>()

  constructor(
    private readonly generate: () => string = newClientMessageId,
    private readonly maxEntries = 128,
  ) {}

  private static storageKey(scope: string, fingerprint: string) {
    return `${scope}\u0000${fingerprint}`
  }

  keyFor(scope: string, fingerprint: string): string {
    const storageKey = SubmissionIdempotency.storageKey(scope, fingerprint)
    const existing = this.keys.get(storageKey)
    if (existing) return existing
    const created = this.generate()
    while (this.keys.size >= this.maxEntries) {
      const oldest = this.keys.keys().next().value
      if (oldest === undefined) break
      this.keys.delete(oldest)
    }
    this.keys.set(storageKey, created)
    return created
  }

  settle(scope: string, fingerprint: string, outcome: SubmissionOutcome) {
    if (outcome === 'success' || outcome === 'conflict') {
      this.keys.delete(SubmissionIdempotency.storageKey(scope, fingerprint))
    }
  }

  clearScope(scope: string) {
    const prefix = `${scope}\u0000`
    for (const key of [...this.keys.keys()]) {
      if (key.startsWith(prefix)) this.keys.delete(key)
    }
  }
}

export function messageFingerprint(content: string, source: string): string {
  return JSON.stringify([content, source])
}

export function versionFingerprint(input: {
  targetMessageId: string
  action: string
  content?: string
  source: string
}): string {
  return JSON.stringify([
    input.targetMessageId,
    input.action,
    input.content ?? null,
    input.source,
  ])
}
