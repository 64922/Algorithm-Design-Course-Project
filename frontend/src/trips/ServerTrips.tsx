import {useEffect, useRef, useState} from 'react'
import {
  ArrowLeft,ArrowRight,CalendarDays,CalendarPlus,Check,Ellipsis,Footprints as Steps,
  GitCompareArrows,MapPinned,MessagesSquare,Search,TrainFront,Users,
} from 'lucide-react'
import {CityGallery,cityImage} from '../Cities'
import {ApiError} from '../services/conversations'
import {formatYuan} from '../services/canvas'
import {listOrders, orderErrorMessage} from '../services/orders'
import {
  copyTrip, deleteTrip, getTripDetail, listTrips, renameTrip, tripErrorMessage,
  type TripDetail, type TripListResult,
} from '../services/trips'
import {ServerTripDetail} from './ServerTripDetail'
import {ServerFootprints} from './ServerFootprints'
import {
  ManageTripDialog, type ManageKind, type ManageTarget,
} from './ServerTripDialogs'
import {
  bannerTrip, buildCompareMetrics, compareLine, emptyCopy,
  filterTrips, formatDateRange, matchesTripFilter, todayLabel, TRIP_FILTERS,
  tripBadgeLabel, tripBannerLabel, tripPhotoCity, tripStatus, tripStateLabel, tripTicketStates,
  type TripDisplayItem, type TripFilter,
} from './serverTripsModel'
import './trips.css'

type Props = {
  onResume: (planId: string) => Promise<void> | void
  onStart: () => void
  notice: (message: string) => void
  onOpenOrder?: (orderId: string) => void
}

function RouteLine({cities}: {cities: string[]}) {
  return <div className="trRoute">{cities.map((city, index) =>
    <span key={index}>{index > 0 && <ArrowRight/>}{city}</span>)}</div>
}

function itemFromDetail(detail: TripDetail, fallback?: TripDisplayItem): TripDisplayItem {
  const {canvas, plan} = detail
  const segments = [...canvas.segments].sort((a, b) => a.position - b.position)
  const cities = segments.length
    ? [segments[0].origin.city, ...segments.map(segment => segment.destination.city)]
    : []
  return {
    id: plan.id,
    title: plan.title,
    status: plan.status,
    tripType: plan.tripType,
    revision: plan.revision,
    ticketState: fallback?.ticketState,
    createdAt: fallback?.createdAt ?? plan.updatedAt,
    updatedAt: plan.updatedAt,
    originCity: segments[0]?.origin.city ?? null,
    destinationCity: segments.at(-1)?.destination.city ?? null,
    cities,
    departureDate: segments[0]?.departureDate ?? null,
    endDate: segments.at(-1)?.departureDate ?? null,
    passengerCount: plan.passengers.length,
    passengerNames: plan.passengers.map(item => item.displayName),
    segmentCount: segments.length,
    totalPriceFen: canvas.totalPriceFen,
  }
}

export function ServerTrips({onResume, onStart, notice, onOpenOrder}: Props) {
  const [data, setData] = useState<TripListResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [ticketStates, setTicketStates] = useState<ReturnType<typeof tripTicketStates> | null>(null)
  const [orderError, setOrderError] = useState('')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<TripFilter>(0)
  const [sort, setSort] = useState<0 | 1>(0)
  const [chosen, setChosen] = useState<string[]>([])
  const [detailId, setDetailId] = useState<string | null>(null)
  const [detail, setDetail] = useState<TripDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [compare, setCompare] = useState(false)
  const [compareDetails, setCompareDetails] = useState<Record<string, TripDetail>>({})
  const [compareLoading, setCompareLoading] = useState(false)
  const [compareError, setCompareError] = useState('')
  const [map, setMap] = useState(false)
  const [dialog, setDialog] = useState<{kind: ManageKind; target: ManageTarget} | null>(null)
  const [dialogPending, setDialogPending] = useState(false)
  const [dialogError, setDialogError] = useState('')
  const [resumingId, setResumingId] = useState<string | null>(null)
  const listToken = useRef(0)
  const orderToken = useRef(0)
  const detailToken = useRef(0)
  const compareToken = useRef(0)

  async function reloadOrderStates() {
    const token = ++orderToken.current
    setOrderError('')
    try {
      const orders = await listOrders()
      if (token === orderToken.current) setTicketStates(tripTicketStates(orders))
    } catch (caught) {
      if (token !== orderToken.current) return
      setTicketStates(null)
      setFilter(0)
      setOrderError(orderErrorMessage(caught, '请稍后重试'))
    }
  }

  async function reloadList(silent = false) {
    const token = ++listToken.current
    void reloadOrderStates()
    if (!silent) {
      setLoading(true)
      setError('')
    }
    try {
      const result = await listTrips()
      if (token !== listToken.current) return
      setData(result)
      setError('')
    } catch (caught) {
      if (token !== listToken.current) return
      const message = tripErrorMessage(caught, '加载行程列表失败，请稍后重试')
      if (silent) notice(message)
      else setError(message)
    } finally {
      if (token === listToken.current) setLoading(false)
    }
  }

  useEffect(() => { void reloadList() }, [])

  async function openDetail(id: string) {
    const token = ++detailToken.current
    setDetailId(id)
    setDetail(null)
    setDetailError('')
    setDetailLoading(true)
    try {
      const result = await getTripDetail(id)
      if (token !== detailToken.current) return
      setDetail(result)
      setDetailError('')
    } catch (caught) {
      if (token !== detailToken.current) return
      setDetailError(tripErrorMessage(caught, '加载计划详情失败，请稍后重试'))
    } finally {
      if (token === detailToken.current) setDetailLoading(false)
    }
  }

  function closeDetail() {
    detailToken.current += 1
    setDetailId(null)
    setDetail(null)
    setDetailError('')
    setDetailLoading(false)
  }

  function backToList() {
    closeDetail()
    setCompare(false)
    setMap(false)
    if (map) void reloadList(true)
  }

  function showDetail(id: string) {
    setCompare(false)
    setMap(false)
    void openDetail(id)
  }

  function toggleChosen(id: string) {
    setChosen(old => old.includes(id)
      ? old.filter(item => item !== id)
      : old.length >= 3 ? old : [...old, id])
  }

  async function loadCompare(ids: string[]) {
    if (ids.length < 2) return
    const token = ++compareToken.current
    setCompareLoading(true)
    setCompareError('')
    try {
      const loaded = await Promise.all(ids.map(id => getTripDetail(id)))
      if (token !== compareToken.current) return
      const next: Record<string, TripDetail> = {}
      for (const detailItem of loaded) next[detailItem.plan.id] = detailItem
      setCompareDetails(next)
    } catch (caught) {
      if (token !== compareToken.current) return
      setCompareError(tripErrorMessage(caught, '加载对比计划失败，请稍后重试'))
    } finally {
      if (token === compareToken.current) setCompareLoading(false)
    }
  }

  function startCompare() {
    if (chosen.length < 2) return
    closeDetail()
    setMap(false)
    setCompare(true)
    void loadCompare(chosen)
  }

  function clearFilters() {
    setFilter(0)
    setQuery('')
    setSort(0)
  }

  async function resumePlan(id: string) {
    if (resumingId) return
    setResumingId(id)
    try {
      await onResume(id)
    } catch (caught) {
      notice(tripErrorMessage(caught, '载入计划失败，请稍后重试'))
    } finally {
      setResumingId(null)
    }
  }

  function ask(kind: ManageKind, target: ManageTarget) {
    setDialogError('')
    setDialog({kind, target})
  }

  function closeDialog() {
    if (dialogPending) return
    setDialog(null)
    setDialogError('')
  }

  async function refreshDialogTarget(kind: ManageKind, id: string) {
    try {
      const result = await listTrips()
      setData(result)
      const updated = result.items.find(item => item.id === id)
      if (updated) {
        setDialog({kind, target: {id: updated.id, title: updated.title, revision: updated.revision}})
      }
    } catch {
      // 刷新失败保留原目标与错误提示，用户可再次重试或关闭。
    }
  }

  function dialogFailure(error: unknown, fallback: string) {
    if (error instanceof ApiError && error.status === 409 && error.code === 'REVISION_CONFLICT') {
      const latest = error.latestRevision ?? dialog?.target.revision ?? 1
      setDialogError(`检测到计划已在其他位置更新（最新版本 ${latest}），请重试。`)
      if (dialog) void refreshDialogTarget(dialog.kind, dialog.target.id)
      return
    }
    setDialogError(tripErrorMessage(error, fallback))
  }

  async function renameFromDialog(title: string) {
    if (!dialog || dialogPending) return
    setDialogPending(true)
    setDialogError('')
    try {
      const result = await renameTrip(dialog.target.id, dialog.target.revision, title)
      setDialog(null)
      notice('已重命名')
      await reloadList(true)
      if (detailId === result.plan.id) void openDetail(result.plan.id)
    } catch (caught) {
      dialogFailure(caught, '重命名失败，请稍后重试')
    } finally {
      setDialogPending(false)
    }
  }

  async function copyFromDialog() {
    if (!dialog || dialogPending) return
    setDialogPending(true)
    setDialogError('')
    try {
      await copyTrip(dialog.target.id, {expectedRevision: dialog.target.revision})
      setDialog(null)
      notice('已复制为独立计划')
      await reloadList(true)
      clearFilters()
      setSort(1)
      setDetailId(null)
      closeDetail()
      setCompare(false)
      setMap(false)
    } catch (caught) {
      dialogFailure(caught, '复制计划失败，请稍后重试')
    } finally {
      setDialogPending(false)
    }
  }

  async function deleteFromDialog() {
    if (!dialog || dialogPending) return
    setDialogPending(true)
    setDialogError('')
    try {
      await deleteTrip(dialog.target.id, dialog.target.revision)
      const removed = dialog.target.id
      setDialog(null)
      notice('计划已删除')
      setChosen(old => old.filter(id => id !== removed))
      if (detailId === removed) closeDetail()
      setCompare(false)
      await reloadList(true)
    } catch (caught) {
      dialogFailure(caught, '删除计划失败，请稍后重试')
    } finally {
      setDialogPending(false)
    }
  }

  const today = data?.today ?? ''
  const items: TripDisplayItem[] = data?.items.map(item => ({
    ...item, ticketState: ticketStates ? ticketStates.get(item.id) : 'UNKNOWN',
  })) ?? []
  const options = {query, filter, sort, today}
  const filtered = filterTrips(items, options)
  const banner = bannerTrip(items, options)
  const selectedDetailItem = detail
    ? itemFromDetail(detail, items.find(item => item.id === detail.plan.id))
    : undefined
  const main = !map && !detailId && !compare && !!data

  function renderBanner(item: TripDisplayItem, featured: boolean, detailMode = false) {
    const photo = cityImage(tripPhotoCity(item))
    const checked = chosen.includes(item.id)
    return <div className="trBanner">
      {photo && <img src={photo.src} alt={photo.place}/>}
      {featured && <div className="trFeaturedTools">
        <button aria-pressed={checked} disabled={chosen.length === 3 && !checked}
          onClick={() => toggleChosen(item.id)}>
          {checked ? <Check/> : <GitCompareArrows/>}{checked ? '已选' : '对比'}
        </button>
        <button aria-label={'管理' + item.title}
          onClick={() => ask('管理行程', {id: item.id, title: item.title, revision: item.revision})}>
          <Ellipsis/>
        </button>
      </div>}
      <div className="trBannerText">
        <div className="trEyebrow"><TrainFront/> {tripBannerLabel(item, today) ?? tripStateLabel(tripStatus(item, today))}</div>
        <h2>{item.title}</h2><RouteLine cities={item.cities}/>
        <div className="trMeta"><CalendarDays/>{formatDateRange(item)}<Users/>{item.passengerCount} 人
          <b>{item.totalPriceFen === null ? '待核实' : formatYuan(item.totalPriceFen)}</b></div>
      </div>
      <div className="trBannerActions">
        {!detailMode && <button onClick={() => showDetail(item.id)}>查看详情 <ArrowRight/></button>}
        <button onClick={() => void resumePlan(item.id)} disabled={resumingId === item.id}>
          <MessagesSquare/>继续规划
        </button>
      </div>
    </div>
  }

  const rowsDetail = chosen
    .map(id => compareDetails[id])
    .filter((value): value is TripDetail => Boolean(value))

  return <div className="scroll trPage">
    <div className={'trWrap trC' + (compare ? ' trCompare' : '')}>
      <div className="trTop">
        {detailId || compare
          ? <button className="trBack" onClick={backToList}><ArrowLeft/>返回行程列表</button>
          : <div className="trTabs">
            <button aria-pressed={!map} onClick={backToList}><MapPinned/>行程计划</button>
            <button aria-pressed={map} onClick={() => { setMap(true); closeDetail(); setCompare(false) }}><Steps/>旅行足迹</button>
          </div>}
        <span className="grow"/>{today && <small>模拟日期　{todayLabel(today)}</small>}
        {main && <button className="primary" onClick={onStart}><CalendarPlus/>规划新行程</button>}
      </div>

      {!!data && !map && orderError && <div role="alert" className="trSelection">
        订单状态加载失败，{orderError}
        <button onClick={() => void reloadOrderStates()}>重试</button>
      </div>}
      {map ? <ServerFootprints onBack={backToList}/>
      : loading && !data ? <div className="trEmpty" role="status"><h2>正在加载行程…</h2></div>
      : error && !data ? <div className="trEmpty"><TrainFront/><h2>行程列表加载失败</h2><p>{error}</p>
        <button className="primary" onClick={() => void reloadList()}>重试</button></div>
      : detailId ? (
        detailLoading ? <div className="trEmpty" role="status"><h2>正在加载计划详情…</h2></div>
          : detailError ? <div className="trEmpty"><h2>计划详情加载失败</h2><p>{detailError}</p>
            <button className="primary" onClick={() => void openDetail(detailId)}>重试</button></div>
          : detail && selectedDetailItem ? <ServerTripDetail detail={detail} banner={renderBanner(selectedDetailItem, false, true)}
            onManage={() => ask('管理行程', {id: detail.plan.id, title: detail.plan.title, revision: detail.plan.revision})}
            onOpenOrder={onOpenOrder}/>
          : null
      ) : compare ? <>
        <h3>已保存计划对比 · {chosen.length} 份</h3>
        {compareLoading ? <div className="trEmpty" role="status"><h2>正在核对已保存计划…</h2></div>
          : compareError ? <div className="trEmpty"><h2>对比计划加载失败</h2><p>{compareError}</p>
            <button className="primary" onClick={() => void loadCompare(chosen)}>重试</button></div>
          : <div className="trGrid" style={{gridTemplateColumns: 'repeat(' + rowsDetail.length + ',1fr)'}}>
            {rowsDetail.map(detailItem => {
              const base = items.find(item => item.id === detailItem.plan.id) ?? itemFromDetail(detailItem)
              const metrics = buildCompareMetrics(detailItem)
              const photo = cityImage(tripPhotoCity(base))
              const state = tripStatus(base, today)
              return <article className="trCard" key={base.id}>
                <button className="trOpen" onClick={() => showDetail(base.id)}>
                  <div className="trPhoto">{photo && <img src={photo.src} alt={photo.place}/>}
                    <span data-state={state}>{tripBadgeLabel(base, today)}</span></div>
                  <div className="trSummary"><h4>{base.title}</h4><RouteLine cities={base.cities}/></div>
                  <div className="trInfo"><span><CalendarDays/>{formatDateRange(base)}</span>
                    <span><Users/>{base.passengerCount} 人</span>
                    <b>{base.totalPriceFen === null ? '待核实' : formatYuan(base.totalPriceFen)}</b></div>
                </button>
                <div className="trMetrics">
                  <p>{metrics.seatLabel} · 人均 {metrics.perPersonText}</p>
                  <p>路上共 {metrics.durationText}</p>
                  {metrics.segments.map(segment => <p key={segment.position}>{compareLine(segment)}</p>)}
                </div>
              </article>
            })}
          </div>}
      </> : <>
        {banner && renderBanner(banner.item, true)}
        {!!items.length && <div className="trFilters">
          {TRIP_FILTERS.map((label, index) => <button key={label} aria-pressed={filter === index}
            disabled={index !== 0 && !ticketStates}
            onClick={() => setFilter(index as TripFilter)}>{label} <small>{!ticketStates && index !== 0
              ? '—' : items.filter(item => matchesTripFilter(item, today, index as TripFilter)).length}</small></button>)}
          <span className="grow"/>
          <label><Search/><input aria-label="搜索行程" placeholder="搜索名称或城市" value={query}
            onChange={event => setQuery(event.target.value)}/></label>
          <select aria-label="行程排序" value={sort} onChange={event => setSort(Number(event.target.value) as 0 | 1)}>
            <option value={0}>出发时间 ↓</option><option value={1}>最近修改</option>
          </select>
        </div>}
        {main && !!chosen.length && <div className="trSelection">已选 {chosen.length} / 3 份计划
          <button onClick={() => setChosen([])}>清空</button>
          <button className="primary" disabled={chosen.length < 2} onClick={startCompare}>开始对比</button>
        </div>}
        {!filtered.length && <div className="trEmpty"><TrainFront/>
          {(() => {
            const copy = emptyCopy(items.length > 0)
            return <><h2>{copy.title}</h2><p>{copy.body}</p>
              <button className="primary" onClick={items.length ? clearFilters : onStart}>{copy.action}<ArrowRight/></button></>
          })()}
        </div>}
        <div className="trGrid">
          {filtered.map(item => {
            const state = tripStatus(item, today)
            const check = chosen.includes(item.id)
            const photo = cityImage(tripPhotoCity(item))
            return <article className="trCard" key={item.id}>
              <button className="trOpen" onClick={() => showDetail(item.id)}>
                <div className="trPhoto">{photo && <img src={photo.src} alt={photo.place}/>}
                  <span data-state={state}>{tripBadgeLabel(item, today)}</span></div>
                <div className="trSummary"><h4>{item.title}</h4><RouteLine cities={item.cities}/></div>
                <div className="trInfo"><span><CalendarDays/>{formatDateRange(item)}</span>
                  <span><Users/>{item.passengerCount} 人</span>
                  <b>{item.totalPriceFen === null ? '待核实' : formatYuan(item.totalPriceFen)}</b></div>
              </button>
              <div className="trActions">
                <button aria-pressed={check} disabled={!check && chosen.length === 3}
                  onClick={() => toggleChosen(item.id)}>
                  {check ? <Check/> : <GitCompareArrows/>}{check ? '已选' : '对比'}
                </button>
                <button onClick={() => void resumePlan(item.id)} disabled={resumingId === item.id}>继续规划</button>
                <button aria-label={'管理' + item.title}
                  onClick={() => ask('管理行程', {id: item.id, title: item.title, revision: item.revision})}>
                  <Ellipsis/>
                </button>
              </div>
            </article>
          })}
        </div>
        {main && !!items.length && !query && filter === 0 && <CityGallery/>}
      </>}
    </div>
    {dialog && <ManageTripDialog key={dialog.kind + dialog.target.id + dialog.target.revision}
      kind={dialog.kind} trip={dialog.target} pending={dialogPending} error={dialogError}
      onClose={closeDialog}
      onAsk={kind => ask(kind, dialog.target)}
      onRename={title => void renameFromDialog(title)}
      onCopy={() => void copyFromDialog()}
      onDelete={() => void deleteFromDialog()}/>}
  </div>
}
