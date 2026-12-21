import {useState} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {X} from 'lucide-react'
import './trips.css'

export function SaveTripDialog({
  title, pending, error, onClose, onUpdate, onCopy,
}: {
  title: string
  pending: boolean
  error: string
  onClose: () => void
  onUpdate: () => void
  onCopy: () => void
}) {
  return <Dialog.Root open onOpenChange={() => { if (!pending) onClose() }}>
    <Dialog.Portal><Dialog.Overlay className="overlay"/>
      <Dialog.Content className="modal trModal" aria-describedby={undefined}>
        <Dialog.Title>保存行程</Dialog.Title>
        <Dialog.Close aria-label="关闭" disabled={pending}><X/></Dialog.Close>
        <p>{title}</p>
        <p>修改计划不会变更已办理的车票。更新后请重新核对出行安排。</p>
        {error && <p role="alert">{error}</p>}
        <button disabled={pending} onClick={onCopy}>另存为新计划</button>
        <button className="primary" disabled={pending} onClick={onUpdate}>更新原计划</button>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

export type ManageKind = '管理行程' | '重命名' | '复制行程' | '删除行程'

export type ManageTarget = {id: string; title: string; revision: number}

export function ManageTripDialog({
  kind, trip, pending, error, onClose, onAsk, onRename, onCopy, onDelete,
}: {
  kind: ManageKind
  trip: ManageTarget
  pending: boolean
  error: string
  onClose: () => void
  onAsk: (kind: ManageKind) => void
  onRename: (title: string) => void
  onCopy: () => void
  onDelete: () => void
}) {
  const [name, rename] = useState(trip.title)
  return <Dialog.Root open onOpenChange={() => { if (!pending) onClose() }}>
    <Dialog.Portal><Dialog.Overlay className="overlay"/>
      <Dialog.Content className="modal trModal" aria-describedby={undefined}>
        <Dialog.Title>{kind}</Dialog.Title>
        <Dialog.Close aria-label="关闭" disabled={pending}><X/></Dialog.Close>
        <p>{trip.title}</p>
        {kind === '管理行程' ? ['重命名', '复制行程', '删除行程'].map(item =>
          <button key={item} disabled={pending} onClick={() => onAsk(item as ManageKind)}>{item}</button>,
        ) : kind === '重命名' ? <form onSubmit={event => {
          event.preventDefault()
          if (name.trim() && !pending) onRename(name.trim())
        }}>
          <input aria-label="行程名称" maxLength={200} value={name} onChange={event => rename(event.target.value)}/>
          <button className="primary" disabled={!name.trim() || pending}>保存名称</button>
        </form> : kind === '删除行程' ? <>
          <p>删除后无法恢复此计划。已办理的订单和乘车记录将保留。</p>
          <button className="trDanger" disabled={pending} onClick={onDelete}>确认删除</button>
        </> : <>
          <button className="primary" disabled={pending} onClick={onCopy}>确认复制</button>
        </>}
        {error && <p role="alert">{error}</p>}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}
