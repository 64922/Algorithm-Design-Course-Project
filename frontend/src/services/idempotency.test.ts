import {describe, expect, it} from 'vitest'
import {
  SubmissionIdempotency,
  messageFingerprint,
  versionFingerprint,
} from './idempotency'

describe('提交幂等键生命周期', () => {
  it('同一逻辑消息重试复用同一 client_message_id，成功或明确冲突后轮换', () => {
    let counter = 0
    const keys = new SubmissionIdempotency(() => `client-${++counter}`)
    const fingerprint = messageFingerprint('周末去上海', 'text')
    const first = keys.keyFor('message:conv-1', fingerprint)
    expect(first).toBe('client-1')
    expect(keys.keyFor('message:conv-1', fingerprint)).toBe(first)

    keys.settle('message:conv-1', fingerprint, 'retryable')
    expect(keys.keyFor('message:conv-1', fingerprint)).toBe(first)

    keys.settle('message:conv-1', fingerprint, 'success')
    const afterSuccess = keys.keyFor('message:conv-1', fingerprint)
    expect(afterSuccess).toBe('client-2')
    keys.settle('message:conv-1', fingerprint, 'conflict')
    expect(keys.keyFor('message:conv-1', fingerprint)).toBe('client-3')
  })

  it('用户改为新内容或不同编辑动作时生成新键，画布变化不破坏同逻辑重试', () => {
    let counter = 0
    const keys = new SubmissionIdempotency(() => `client-${++counter}`)
    const original = messageFingerprint('原问题', 'text')
    const changed = messageFingerprint('新问题', 'text')
    const originalKey = keys.keyFor('message:conv-1', original)
    expect(keys.keyFor('message:conv-1', changed)).not.toBe(originalKey)
    expect(messageFingerprint('原问题', 'text')).toBe(original)
    expect(messageFingerprint('原问题', 'voice')).not.toBe(original)

    const edit = versionFingerprint({
      targetMessageId: 'u-1',
      action: 'EDIT',
      content: '改后问题',
      source: 'text',
    })
    expect(
      versionFingerprint({
        targetMessageId: 'u-1',
        action: 'EDIT',
        content: '改后问题',
        source: 'text',
      }),
    ).toBe(edit)
    expect(
      versionFingerprint({
        targetMessageId: 'u-1',
        action: 'EDIT',
        content: '另一问题',
        source: 'text',
      }),
    ).not.toBe(edit)
    expect(
      versionFingerprint({
        targetMessageId: 'u-1',
        action: 'REGENERATE',
        source: 'text',
      }),
    ).not.toBe(edit)
    const retry = versionFingerprint({
      targetMessageId: 'u-1',
      action: 'RETRY',
      source: 'text',
    })
    const retryKey = keys.keyFor('version:conv-1', retry)
    expect(keys.keyFor('version:conv-1', retry)).toBe(retryKey)
    keys.clearScope('version:conv-1')
    expect(keys.keyFor('version:conv-1', retry)).not.toBe(retryKey)
  })
})
