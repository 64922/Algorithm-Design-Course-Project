import {useEffect, useState} from 'react'
import {Search, TrainFront, History, ArrowRight, Tickets} from 'lucide-react'
import {cityImage} from '../Cities'
import {formatYuan, sourceLabel} from '../services/canvas'
import {
  getOrderDetail,
  listOrders,
  orderErrorMessage,
  type OrderDetail,
  type OrderEvent,
  type OrderSummary,
  type OrderTicket,
} from '../services/orders'
import {localClock, localDate} from '../planner/serverTime'
import {
  ORDER_FILTERS,
  eventLabel,
  filterOrders,
  orderStatusLabel,
  seatTypeLabel,
  shanghaiToday,
  ticketStatusLabel,
  type OrderFilter,
} from './ordersModel'
import {ServerOrderChange} from './ServerOrderChange'
import {ServerOrderRefund} from './ServerOrderRefund'
import './studio.css'

type Props = {
  focusOrderId?: string | null
  onFocusConsumed?: () => void
}

function routePhoto(order: OrderSummary) {
  return cityImage(order.routeCities[1] ?? order.routeCities[0] ?? '')
}

function TicketRow({ticket}: {ticket: OrderTicket}) {
  const crossDay = localDate(ticket.departureAt) !== localDate(ticket.arrivalAt)
  return <div className="sxTicket">
    <div>
      <b>{ticket.passengerName}　{ticket.trainNumber}</b>
      <small>{localDate(ticket.departureAt)} · {localClock(ticket.departureAt)} – {localClock(ticket.arrivalAt)}{crossDay ? '（次日）' : ''}</small>
    </div>
    <div>
      {ticket.originStation.name} <ArrowRight/> {ticket.destinationStation.name}
      <small>{seatTypeLabel(ticket.seatType)} · {sourceLabel(ticket.source)} · 第 {ticket.segmentPosition} 段 / 区间 {ticket.legPosition}</small>
    </div>
    <b>{formatYuan(ticket.priceFen)}</b>
    <div><small>{ticketStatusLabel(ticket.status)}</small></div>
  </div>
}

function HistoryLine({event}: {event: OrderEvent}) {
  const count = event.eventType === 'CHANGE_SUCCEEDED'
    ? Math.ceil(event.ticketIds.length / 2)
    : event.ticketIds.length
  return <p>
    <TrainFront/> {eventLabel(event.eventType)} · {count} 张
    {event.amountFen !== null ? ` · ${formatYuan(event.amountFen)}` : ''}
    {' '}· {localDate(event.createdAt)} {localClock(event.createdAt)}
  </p>
}

function OrderDetailView({detail, loading, error, onRetry, onRefunded}: {
  detail: OrderDetail | null
  loading: boolean
  error: string
  onRetry: () => void
  onRefunded: () => void | Promise<void>
}) {
  if (loading && !detail) {
    return <div className="sxDetail"><div className="sxBox" role="status">正在加载订单详情…</div></div>
  }
  if (error) {
    return <div className="sxDetail"><div className="sxBox" role="alert">{error}
      <button onClick={onRetry}>重试</button></div></div>
  }
  if (!detail) return null
  const photo = routePhoto(detail)
  const byLeg = [...detail.tickets].sort((a, b) =>
    a.segmentPosition - b.segmentPosition
    || a.legPosition - b.legPosition
    || a.passengerPosition - b.passengerPosition)
  return <div className="sxDetail">
    <div className="sxHero">
      {photo && <img src={photo.src} alt={photo.place}/>}
      <div>
        <small>模拟订单　{detail.orderNumber}　·　{orderStatusLabel(detail.status)}</small>
        <h2>{detail.title}</h2>
        {detail.routeCities.join(' → ')}　·　{detail.ticketCount} 张票　·　原票总额 {formatYuan(detail.totalAmountFen)}
        <small>模拟出票于 {localDate(detail.createdAt)} {localClock(detail.createdAt)}，不产生真实支付或乘车效力。</small>
      </div>
    </div>
    <section className="sxBox">
      <h3><Tickets/>乘车明细 <small>{detail.ticketCount} 张票 · 按乘车人与乘车区间展示</small></h3>
      {byLeg.map(ticket => <TicketRow key={ticket.ticketId} ticket={ticket}/>)}
      <p>模拟购票与订单查阅已开放；退票与改签支持对已出票票据逐张选择、只读试算并文字确认，不提供绕过对话的直接写交易接口。</p>
    </section>
    <ServerOrderRefund key={detail.orderId} detail={detail} onRefunded={onRefunded}/>
    <ServerOrderChange key={`change-${detail.orderId}`} detail={detail} onChanged={onRefunded}/>
    <section className="sxBox">
      <h3><History/>操作记录</h3>
      {detail.history.length
        ? detail.history.map(event => <HistoryLine key={event.eventId} event={event}/>)
        : <p>暂无操作记录</p>}
    </section>
  </div>
}

export function ServerOrders({focusOrderId = null, onFocusConsumed}: Props) {
  const [items, setItems] = useState<OrderSummary[] | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<OrderFilter>(0)
  const [selected, setSelected] = useState<string>('')
  const [detail, setDetail] = useState<OrderDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [detailNonce, setDetailNonce] = useState(0)
  const today = shanghaiToday()

  async function reload() {
    setLoading(true)
    setError('')
    try {
      const result = await listOrders()
      setItems(result)
    } catch (caught) {
      setError(orderErrorMessage(caught, '加载订单列表失败，请稍后重试'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { void reload() }, [])
  useEffect(() => {
    if (!focusOrderId || !items) return
    if (items.some(item => item.orderId === focusOrderId)) {
      setFilter(0)
      setQuery('')
      setSelected(focusOrderId)
    }
    onFocusConsumed?.()
  }, [focusOrderId, items])

  useEffect(() => {
    if (!selected) {
      setDetail(null)
      setDetailError('')
      return
    }
    let cancelled = false
    setDetailError('')
    setDetailLoading(true)
    void getOrderDetail(selected).then(result => {
      if (cancelled) return
      setDetail(result)
      setDetailError('')
    }).catch(caught => {
      if (cancelled) return
      setDetailError(orderErrorMessage(caught, '加载订单详情失败，请稍后重试'))
    }).finally(() => {
      if (!cancelled) setDetailLoading(false)
    })
    return () => { cancelled = true }
  }, [selected, detailNonce])

  function refreshAfterRefund() {
    setDetailNonce(value => value + 1)
    return reload()
  }

  const visible = filterOrders(items ?? [], {query, filter, today})
  const active = visible.find(item => item.orderId === selected) ?? visible[0]
  useEffect(() => {
    if (active && active.orderId !== selected) setSelected(active.orderId)
  }, [active?.orderId, selected])

  function reset() {
    setQuery('')
    setFilter(0)
  }

  return <div className="sx scroll"><div className="sxWrap">
    <div className="sxLine">
      <div className="sxTabs">{ORDER_FILTERS.map((label, index) =>
        <button key={label} aria-pressed={filter === index}
          onClick={() => setFilter(index as OrderFilter)}>{label}</button>)}
      </div>
      <label className="sxSearch">
        <Search/>
        <input aria-label="搜索订单" placeholder="订单号、城市或乘车人"
          value={query} onChange={event => setQuery(event.target.value)}/>
      </label>
    </div>
    {loading && items === null ? <div className="sxBox" role="status">正在加载订单…</div>
      : error && items === null ? <div className="sxBox" role="alert">{error}
        <button onClick={() => void reload()}>重试</button></div>
      : !items?.length ? <div className="sxBox">暂无模拟订单。请在对话中完成方案选择并明确确认模拟购票。</div>
      : !active ? <div className="sxBox">没有匹配的订单。<button onClick={reset}>重置搜索</button></div>
      : <div className="sxSplit">
        <div className="sxList">
          {visible.map(item => {
            const photo = routePhoto(item)
            return <button key={item.orderId} aria-pressed={active.orderId === item.orderId}
              onClick={() => setSelected(item.orderId)}>
              {photo && <img src={photo.src} alt=""/>}
              <span>
                <b>{item.title}</b>
                <small>{item.departureDate ?? '日期待核实'} · {item.passengerNames.length} 人</small>
                <small>{item.orderNumber}</small>
              </span>
            </button>
          })}
        </div>
        <OrderDetailView detail={detail && detail.orderId === active.orderId ? detail : null}
          loading={detailLoading || (detail === null && !detailError)}
          error={detailError}
          onRetry={() => setDetailNonce(value => value + 1)}
          onRefunded={refreshAfterRefund}/>
      </div>}
  </div></div>
}
