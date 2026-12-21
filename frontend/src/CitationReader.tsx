import {useEffect, useRef, useState} from 'react'
import {ArrowUpRight, BookOpen, X} from 'lucide-react'
import type {KnowledgeCitation} from './services/citations'
import {getKnowledge, type KnowledgeDetail} from './services/knowledge'

function errorText(error: unknown) {
  return error instanceof Error && error.message
    ? error.message
    : '请求失败，请稍后重试'
}

export function CitationReader({
  citations,
  selectedIndex,
  select,
  close,
}: {
  citations: KnowledgeCitation[]
  selectedIndex: number
  select: (index: number) => void
  close: () => void
}) {
  const selected =
    citations.find(item => item.index === selectedIndex) ?? citations[0]
  const button = useRef<HTMLButtonElement>(null)
  const closeRef = useRef(close)
  closeRef.current = close
  const citationKey = selected
    ? `${selected.documentId}\u0000${selected.chunkId}\u0000${selected.version}`
    : ''
  const [manualVersion, setManualVersion] = useState<{
    key: string
    version: string
  } | null>(null)
  const version =
    manualVersion && manualVersion.key === citationKey
      ? manualVersion.version
      : selected?.version
  const [detail, setDetail] = useState<KnowledgeDetail | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    button.current?.focus({preventScroll: true})
    function esc(event: KeyboardEvent) {
      if (event.key === 'Escape') closeRef.current()
    }
    window.addEventListener('keydown', esc)
    return () => window.removeEventListener('keydown', esc)
  }, [])

  useEffect(() => {
    if (!selected) return
    let cancelled = false
    setStatus('loading')
    setError('')
    setDetail(null)
    void getKnowledge(selected.documentId, version)
      .then(data => {
        if (cancelled) return
        setDetail(data)
        setStatus('ready')
      })
      .catch(fetchError => {
        if (cancelled) return
        setDetail(null)
        setStatus('error')
        setError(errorText(fetchError))
      })
    return () => {
      cancelled = true
    }
  }, [selected?.documentId, selected?.chunkId, selected?.version, version, retry])

  if (!selected) return null
  const sectionNames = new Map(
    (detail?.chunks ?? []).map(chunk => [chunk.id, chunk.section]),
  )
  const notFound =
    error.includes('不存在') || error.includes('不可用')

  return (
    <aside className="reader" aria-label="来源阅读">
      <div className="flex items-center justify-between">
        <b>
          <BookOpen />　来源阅读
        </b>
        <button ref={button} aria-label="关闭来源" onClick={close}>
          <X />
        </button>
      </div>
      <div className="publisher">
        {selected.publisher} · 知识原文
      </div>
      <h2>{selected.title}</h2>
      {citations.length > 1 && (
        <div className="citationNav" aria-label="本轮引用">
          {citations.map(item => (
            <button
              key={`${item.index}-${item.chunkId}`}
              type="button"
              aria-pressed={item.index === selected.index}
              onClick={() => select(item.index)}
            >
              引用 {item.index} · {item.section}
            </button>
          ))}
        </div>
      )}
      <p>
        {selected.section}　/　{selected.location}　/　版本 {selected.version}
      </p>
      <blockquote>“{selected.excerpt}”</blockquote>
      {status === 'loading' && (
        <p role="status">正在加载原版本原文…</p>
      )}
      {status === 'error' && (
        <div className="readerNotice" role="alert">
          <p>
            {notFound ? '原版本不可用：' : '加载知识原文失败：'}
            {error}
            {notFound ? '该引用指向的版本已被移除或不再可用。' : ''}
          </p>
          <button
            type="button"
            onClick={() => setRetry(value => value + 1)}
          >
            重试
          </button>
        </div>
      )}
      {status === 'ready' && detail && (
        <>
          {!detail.available && (
            <div className="readerNotice" role="status">
              该版本当前不可用：{detail.unavailableReason ?? '未说明原因'}。
              {detail.chunks.length
                ? '以下为已核验的历史原文，仅供参考。'
                : '未展示原文片段。'}
            </div>
          )}
          <small>
            发布机构：{detail.publisher} · 适用范围：{detail.scope}
          </small>
          <small>
            生效日期：{detail.effectiveAt ?? '未标注'} · 失效日期：
            {detail.expiresAt ?? '未标注'} · 核验日期：
            {detail.verifiedAt ?? '未核验'}
          </small>
          <small>
            原文更新时间未标注 · 内容来自人工核验的官方资料快照，办理前请核对原文
          </small>
          {detail.chunks.length > 0 && (
            <div className="readerChunks">
              {detail.chunks.map(chunk => (
                <section
                  key={chunk.id}
                  className={
                    'readerChunk' +
                    (chunk.id === selected.chunkId &&
                    detail.version === selected.version
                      ? ' current'
                      : '')
                  }
                  aria-label={chunk.section}
                >
                  <h3>
                    {chunk.section}
                    <small>{chunk.location}</small>
                  </h3>
                  <p className="readerChunkContent">{chunk.content}</p>
                  {chunk.relatedIds.length > 0 && (
                    <p className="readerRelated">
                      关联条款：
                      {chunk.relatedIds
                        .map(id => sectionNames.get(id) ?? id)
                        .join('；')}
                    </p>
                  )}
                </section>
              ))}
            </div>
          )}
          {detail.versions.length > 0 && (
            <>
              <h3>版本记录</h3>
              <div className="sxVersions">
                {detail.versions.map(item => (
                  <button
                    key={item.id}
                    type="button"
                    aria-pressed={item.version === detail.version}
                    onClick={() =>
                      setManualVersion({key: citationKey, version: item.version})
                    }
                  >
                    {item.version}
                    {!item.available ? '（不可用）' : ''}
                  </button>
                ))}
              </div>
            </>
          )}
          <a
            href={detail.sourceUrl}
            target="_blank"
            rel="noreferrer"
          >
            {detail.publisher} · {detail.title} · {detail.version}{' '}
            <ArrowUpRight />
          </a>
        </>
      )}
      {status !== 'ready' && (
        <a href={selected.sourceUrl} target="_blank" rel="noreferrer">
          {selected.publisher} · {selected.title} · {selected.version}{' '}
          <ArrowUpRight />
        </a>
      )}
    </aside>
  )
}
