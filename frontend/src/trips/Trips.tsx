import {useState} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {Search,Ellipsis,CalendarDays,ArrowRight,ArrowLeft,TrainFront,Users,RotateCcw,Footprints as Steps,MapPinned,Check,GitCompareArrows,MessagesSquare,X,CalendarPlus} from 'lucide-react'
import {CityGallery,cityImage} from '../Cities'
import {Segment} from '../planner/Ticket'
import {quote,duration,destinations,seats,type Trip} from '../planner/model'
import {Footprints} from './Footprints'
import {days,filters,pathOf,scenes,status,today,type Library,type RecordTrip} from './library'
import './trips.css'

export function TripReview({l,launch}:{l:Library,launch:(i:number)=>void}){
 return <div className="planTools trTools">
 {['A','B','C'].map((s,i)=><button key={s} aria-pressed={s===l.style} onClick={()=>l.setStyle(s)}>{s} {['列表','影集','聚焦'][i]}</button>)}
 <select aria-label="行程场景" value={l.scene} onChange={e=>launch(+e.target.value)}>
 {scenes.map((s,i)=><option key={s} value={i}>0{i+1}　{s}</option>)}</select>
 <button title="重置行程场景" onClick={()=>launch(l.scene)}><RotateCcw/></button></div>
}
function dates(t:Trip){
 return t.dates[0].replaceAll('-','.')+(t.dates.length>1?' – '+t.dates.at(-1)!.slice(5).replace('-','.'):'')
}
function photo(t:Trip){
 return cityImage(destinations(t)[0])
}
function RouteLine({t}:{t:Trip}){
 return <div className="trRoute">{pathOf(t).map((city,i)=><span key={i}>{i>0&&<ArrowRight/>}{city}</span>)}</div>
}
type Props={l:Library,resume:(p:RecordTrip)=>void,start:()=>void,orders:()=>void}
function Banner({p,l,resume,detail=false,toggle}:{p:RecordTrip,detail?:boolean,toggle?:(id:number)=>void}&Pick<Props,'l'|'resume'>){
 const {t}=p
 return <div className="trBanner">
  <img src={photo(t)?.src} alt={photo(t)?.place}/>
  {toggle&&<div className="trFeaturedTools">
   <button aria-pressed={l.chosen.includes(p.id)} onClick={()=>toggle(p.id)} disabled={l.chosen.length===3&&!l.chosen.includes(p.id)}>{l.chosen.includes(p.id)?<Check/>:<GitCompareArrows/>}{l.chosen.includes(p.id)?'已选':'对比'}</button>
   <button aria-label={'管理'+t.name} onClick={()=>l.ask({kind:'管理行程',p})}><Ellipsis/></button>
  </div>}
  <div className="trBannerText">
   <div className="trEyebrow"><TrainFront/> {status(p)===2?'距出发还有 '+days(t)+' 天':filters[status(p)]}</div>
   <h2>{t.name}</h2><RouteLine t={t}/>
   <div className="trMeta"><CalendarDays/>{dates(t)}<Users/>{t.riders.length} 人 <b>¥{quote(t).total}</b></div>
  </div>
  <div className="trBannerActions">
   {!detail&&<button onClick={()=>l.show(p.id)}>查看详情 <ArrowRight/></button>}
   <button onClick={()=>resume(p)}><MessagesSquare/>继续规划</button>
  </div>
 </div>
}
function Detail({p,l,resume,orders}:{p:RecordTrip}&Pick<Props,'l'|'resume'|'orders'>){
 const {t}=p,{legs,total,budget}=quote(t)
 return <>
 <Banner {...{p,l,resume}} detail/>
 <div className="trDetails">
  <div className="trTime"><h3>行程时间线</h3>
  {legs.map((leg,i)=><div key={i}>
   {i>0&&<div className="prStay">{legs[i-1].city}停留 · {duration((Date.parse(leg.date)-Date.parse(legs[i-1].date))/60000+leg.rides[0].start-legs[i-1].rides.at(-1)!.end)}</div>}
   <Segment trip={t} leg={leg}/>
  </div>)}</div>
  <aside><h3>费用摘要</h3><p>{t.riders.join('、')} · {seats[t.seat]}</p>
  {legs.map((leg,i)=><div key={i}>{pathOf(t)[i]} → {leg.city}<b>¥{leg.cost}</b></div>)}
  <div>全程合计<strong>¥{total}</strong></div><div>人均费用<b>¥{total/t.riders.length}</b></div>
  {budget!==null&&<div>总预算<b>¥{budget}</b></div>}
  <h3>关联订单</h3>{p.order?<button onClick={orders}>{p.order}<ArrowRight/></button>:<p>暂未关联模拟订单</p>}
  <button onClick={()=>l.ask({kind:'管理行程',p})}>管理行程 <Ellipsis/></button></aside>
 </div></>
}
export function Trips({l,resume,start,orders}:Props){
 const {items,query,filter,chosen}=l
 const selected=items.find(p=>p.id===l.detail)
 const filtered=items.filter(p=>(!filter||status(p)===filter)&&[p.t.name,...pathOf(p.t)].some(s=>s.includes(query.trim())))
 filtered.sort((a,b)=>l.sort?b.edited-a.edited:b.t.dates[0].localeCompare(a.t.dates[0]))
 const next=l.style==='C'&&!query&&!l.sort?filtered.filter(p=>status(p)===2).at(-1):undefined
 const rows=l.compare?chosen.map(id=>items.find(p=>p.id===id)!):filtered.filter(p=>p!==next)
 const main=!l.map&&!selected&&!l.compare
 function toggle(id:number){l.choose(chosen.includes(id)?chosen.filter(i=>i!==id):[...chosen,id])}
 return <div className="scroll trPage" key={l.detail+'-'+l.map+'-'+l.compare+'-'+l.scene}>
 <div className={'trWrap tr'+l.style+(l.compare?' trCompare':'')}>
 <div className="trTop">
 {selected||l.compare?<button className="trBack" onClick={l.list}><ArrowLeft/>返回行程列表</button>:
 <div className="trTabs"><button aria-pressed={!l.map} onClick={l.list}><MapPinned/>行程计划</button>
 <button aria-pressed={l.map} onClick={()=>l.atlas(true)}><Steps/>旅行足迹</button></div>}
 <span className="grow"/><small>模拟日期　{today.replaceAll('-','.')}</small>
 {main&&<button className="primary" onClick={start}><CalendarPlus/>规划新行程</button>}
 </div>
 {l.map?<Footprints/>:selected?<Detail {...{p:selected,l,resume,orders}}/>:<>
 {next&&<Banner {...{p:next,l,resume,toggle}}/>}
 {l.compare?<h3>已保存计划对比 · {chosen.length} 份</h3>:!!items.length&&<div className="trFilters">
 {filters.map((s,i)=><button key={i} aria-pressed={filter===i} onClick={()=>l.select(i)}>{s} <small>{i?items.filter(p=>status(p)===i).length:items.length}</small></button>)}
 <span className="grow"/>
 <label><Search/><input aria-label="搜索行程" placeholder="搜索名称或城市" value={query} onChange={e=>l.search(e.target.value)}/></label>
 <select aria-label="行程排序" value={l.sort} onChange={e=>l.orderBy(+e.target.value)}><option value={0}>出发时间 ↓</option><option value={1}>最近修改</option></select>
 </div>}
 {main&&!!chosen.length&&<div className="trSelection">已选 {chosen.length} / 3 份计划
 <button onClick={()=>l.choose([])}>清空</button><button className="primary" disabled={chosen.length<2} onClick={()=>l.inspect(true)}>开始对比</button></div>}
 {!filtered.length&&!l.compare&&<div className="trEmpty"><TrainFront/><h2>{items.length?'没有匹配的行程':'下一站，想去哪里？'}</h2>
 <p>{items.length?'换个城市名，或清除筛选条件。':'与 RailMind 聊聊你的出行计划，保存后就能在这里继续。'}</p>
 <button className="primary" onClick={items.length?l.clear:start}>{items.length?'清除筛选':'开始规划'}<ArrowRight/></button></div>}
 <div className="trGrid" style={l.compare?{gridTemplateColumns:'repeat('+rows.length+',1fr)'}:undefined}>
 {rows.map(p=>{
  const {t,id}=p,check=chosen.includes(id),q=quote(t)
  return <article className="trCard" key={id}>
   <button className="trOpen" onClick={()=>{l.inspect(false);l.show(id)}}>
    <div className="trPhoto"><img src={photo(t)?.src} alt={photo(t)?.place}/><span data-state={status(p)}>{filters[status(p)]}</span></div>
    <div className="trSummary"><h4>{t.name}</h4><RouteLine t={t}/></div>
    <div className="trInfo"><span><CalendarDays/>{dates(t)}</span><span><Users/>{t.riders.length} 人</span><b>¥{q.total}</b></div>
   </button>
   {l.compare?<div className="trMetrics">
    <p>{seats[t.seat]} · 人均 ¥{q.total/t.riders.length}</p>
    <p>路上共 {duration(q.legs.reduce((a,x)=>a+x.rides.at(-1)!.end-x.rides[0].start,0))}</p>
    {q.legs.map((leg,i)=><p key={i}>{leg.date.slice(5)}　到{leg.city} · {leg.rides.map(x=>x.code).join(' / ')}</p>)}
   </div>:<div className="trActions">
    <button aria-pressed={check} disabled={!check&&chosen.length===3} onClick={()=>toggle(id)}>{check?<Check/>:<GitCompareArrows/>}{check?'已选':'对比'}</button>
    <button onClick={()=>resume(p)}>继续规划</button>
    <button aria-label={'管理'+t.name} onClick={()=>l.ask({kind:'管理行程',p})}><Ellipsis/></button>
   </div>}
  </article>
 })}
 </div>
 {main&&!!items.length&&!query&&!filter&&<CityGallery/>}
 </>}
 </div></div>
}

export function LibraryDialog({l,active,notice}:{l:Library,active:number,notice:(s:string)=>void}){
 const {edit}=l
 const [name,rename]=useState(edit?.p?.t.name??'')
 if(!edit)return null
 const {kind,p,draft}=edit
 function save(copy:boolean){
  const t=draft??p!.t
  const id=l.commit(copy?undefined:p,copy?{...t,name:t.name+' · 副本'}:t)
  l.bind({session:active,id});l.clear();l.list();notice(copy?'已另存副本':'已保存行程')
 }
 return <Dialog.Root open onOpenChange={()=>l.ask(undefined)}><Dialog.Portal><Dialog.Overlay className="overlay"/>
 <Dialog.Content className="modal trModal" aria-describedby={undefined}>
 <Dialog.Title>{kind}</Dialog.Title><Dialog.Close aria-label="关闭"><X/></Dialog.Close>
 <p>{draft?.name??p?.t.name}</p>
 {kind==='管理行程'?['重命名','复制行程','删除行程'].map(k=><button key={k} onClick={()=>l.ask({kind:k,p})}>{k}</button>):
 kind==='重命名'?<form onSubmit={e=>{e.preventDefault();if(name.trim()){l.commit(p,{...p!.t,name:name.trim()},true);notice('已重命名')}}}>
 <input aria-label="行程名称" maxLength={30} value={name} onChange={e=>rename(e.target.value)}/><button className="primary" disabled={!name.trim()}>保存名称</button></form>:
 kind==='删除行程'?<><p>删除后无法恢复此计划。已办理的订单和乘车记录将保留。</p><button className="trDanger" onClick={()=>{l.remove(p!);notice('计划已删除')}}>确认删除</button></>:
 kind==='复制行程'?<button className="primary" onClick={()=>{l.commit(undefined,{...p!.t,confirmed:false,name:p!.t.name+' · 副本'});l.list();l.clear();l.orderBy(1);notice('已复制为独立计划')}}>确认复制</button>:
 <><p>修改计划不会变更已办理的车票。更新后请重新核对出行安排。</p>
 <button onClick={()=>save(true)}>另存为新计划</button><button className="primary" onClick={()=>save(false)}>更新原计划</button></>}
 </Dialog.Content></Dialog.Portal></Dialog.Root>
}
