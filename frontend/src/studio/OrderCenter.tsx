import type {Trip} from '../planner/model'
import {Orders, type useTickets} from './Orders'
import {ServerOrders} from './ServerOrders'

// 正式入口切换真实只读订单中心，离线评审页面保持原 Orders 演示与基准。
export function OrderCenter({formal, tickets, added, focusOrderId, onFocusConsumed}: {
  formal: boolean
  tickets: ReturnType<typeof useTickets>
  added: Trip[]
  focusOrderId: string | null
  onFocusConsumed: () => void
}) {
  if (formal) {
    return <ServerOrders focusOrderId={focusOrderId} onFocusConsumed={onFocusConsumed}/>
  }
  return <Orders state={tickets} added={added}/>
}
