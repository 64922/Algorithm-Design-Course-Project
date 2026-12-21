import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
import type {KnowledgeCitation} from './services/citations'

export type CitationHandler = (index: number, citations?: KnowledgeCitation[]) => void

export function CitationMarkdown({
  text,
  citations,
  fallback,
  open,
}: {
  text: string
  citations?: KnowledgeCitation[]
  fallback?: Array<{title: string; quote: string}>
  open: CitationHandler
}) {
  return (
    <Markdown
      remarkPlugins={[gfm]}
      skipHtml
      components={{
        img: () => null,
        a: ({href, children}) => {
          const match = href?.match(/^#ref(\d+)$/)
          const n = match ? Number(match[1]) : 0
          if (n) {
            const citation = citations?.[n - 1]
            if (citation) {
              return (
                <button
                  className="ref"
                  aria-label={'引用 ' + n}
                  onClick={() => open(n, citations)}
                >
                  {n}
                  <span role="tooltip">
                    <b>
                      {citation.publisher} · {citation.title}
                    </b>
                    <span>
                      {citation.section} · {citation.location} · 版本{' '}
                      {citation.version}
                    </span>
                    “{citation.excerpt}”
                  </span>
                </button>
              )
            }
            const clause = fallback?.[n - 1]
            if (clause) {
              return (
                <button
                  className="ref"
                  aria-label={'引用 ' + n}
                  onClick={() => open(n)}
                >
                  {n}
                  <span role="tooltip">
                    <b>12306 · {clause.title}</b>“{clause.quote}”
                  </span>
                </button>
              )
            }
            return <>{children}</>
          }
          if (href && /^https?:\/\//i.test(href)) {
            return (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            )
          }
          return <>{children}</>
        },
      }}
    >
      {text}
    </Markdown>
  )
}
