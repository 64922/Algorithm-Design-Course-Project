import type {ReactNode} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {X} from 'lucide-react'
import type {Entry} from './History'
import type {Conversation} from './services/conversations'

export function AppDialogs({
  dialog,
  search,
  setSearch,
  formal,
  searchHits,
  entryForSearch,
  openEntry,
  runSearch,
  editing,
  confirmEdit,
  links,
  close,
}: {
  dialog: string
  search: string
  setSearch: (value: string) => void
  formal: boolean
  searchHits: Conversation[] | null
  entryForSearch: (item: Conversation) => Entry
  openEntry: (entry: Entry) => void
  runSearch: (value: string) => void
  editing: Entry | undefined
  confirmEdit: () => void
  links: (filter: string) => ReactNode[]
  close: () => void
}) {
  return (
    <Dialog.Root
      open={!!dialog}
      onOpenChange={open => {
        if (!open) close()
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="modal" aria-describedby={undefined}>
          <Dialog.Title>{dialog}</Dialog.Title>
          <Dialog.Close aria-label="关闭">
            <X />
          </Dialog.Close>
          {dialog === '搜索会话' ? (
            <>
              <input
                autoFocus
                placeholder="搜索最近对话"
                value={search}
                onChange={event => {
                  const value = event.target.value
                  setSearch(value)
                  if (formal) void runSearch(value)
                }}
              />
              {formal ? (
                searchHits === null ? (
                  '搜索中…'
                ) : searchHits.length ? (
                  searchHits.map(item => {
                    const hit = entryForSearch(item)
                    return (
                      <button
                        key={item.id}
                        className="history"
                        onClick={() => openEntry(hit)}
                      >
                        {hit.title}
                      </button>
                    )
                  })
                ) : (
                  '没有匹配的对话'
                )
              ) : links(search).length ? (
                links(search)
              ) : (
                '没有匹配的对话'
              )}
            </>
          ) : editing && (dialog === '重命名' || dialog === '删除') ? (
            <form
              onSubmit={event => {
                event.preventDefault()
                if (dialog === '删除' || search.trim()) void confirmEdit()
              }}
            >
              {dialog === '重命名' ? (
                <input
                  autoFocus
                  aria-label="会话名称"
                  maxLength={60}
                  value={search}
                  onChange={event => setSearch(event.target.value)}
                />
              ) : (
                <p>
                  {formal
                    ? `删除「${editing.title}」？删除后无法恢复，会话消息与执行记录将一并清理。`
                    : `删除「${editing.title}」？本次打开期间无法恢复。`}
                </p>
              )}
              <button className="primary" disabled={!search.trim()}>
                确认{dialog}
              </button>
            </form>
          ) : (
            <>
              <p>
                线路手册 · 在「我的行程」查看城市影集。点击新建对话回到首页。
              </p>
              <p>
                {formal
                  ? '会话历史与对话回复已保存到本机数据库；行程与订单仍为本地演示数据。'
                  : '可试用六条精选路线往返、对比方案、修改人数、学生票咨询。数据仅保留在当前页面，尚未连接后端。'}
              </p>
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
