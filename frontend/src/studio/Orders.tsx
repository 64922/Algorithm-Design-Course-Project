import {useState} from 'react'
import {Search,TrainFront,History,ArrowRight,Tickets} from 'lucide-react'
import {clock,quote,seats,type Trip} from '../planner/model'
import {orders,pathOf,today} from '../trips/library'
import {cityImage} from '../Cities'

type Item={id:string,t:Trip}
type Changes=Record<string,{code:string,price:number,start:number,end:number,refunded:boolean}>
export function useTickets(){
 const [changes,set]=useState<Changes>({}),[logs,log]=useState<{id:string,msg:string}[]>([])
 const [selected,pick]=useState('')
 return {changes,set,logs,log,selected,pick}
}
export function Orders({state,added}:{state:ReturnType<typeof useTickets>,added:Trip[]}){
 const {selected,pick}=state
 const [query,search]=useState(''),[filter,filterBy]=useState(0)
 const items:Item[]=[...added.map((t,i)=>({t,id:'RM-P'+(added.length-i)})),...orders.map(p=>({t:p.t,id:p.order!}))]
 const visible=items.filter(({id,t})=>(!filter||(filter===1?t.dates.at(-1)!>=today:t.dates.at(-1)!<today))&&
  [id,...pathOf(t),...t.riders,t.name].some(v=>v.toLowerCase().includes(query.trim().toLowerCase())))
 const active=visible.find(p=>p.id===selected)??visible[0]
 return <div className="sx scroll"><div className="sxWrap">
 <div className="sxLine"><div className="sxTabs">{['全部订单','近期行程','历史行程'].map((v,i)=><button aria-pressed={filter===i} key={v} onClick={()=>filterBy(i)}>{v}</button>)}</div>
 <label className="sxSearch"><Search/><input aria-label="搜索订单" placeholder="订单号、城市或乘车人" value={query} onChange={e=>search(e.target.value)}/></label></div>
 {!active?<div className="sxBox">没有匹配的订单。<button onClick={()=>{search('');filterBy(0)}}>重置搜索</button></div>:
 <div className="sxSplit"><div className="sxList">{visible.map(({t,id})=><button key={id} aria-pressed={active.id===id} onClick={()=>pick(id)}>
 <img src={cityImage(pathOf(t)[1])?.src} alt=""/><span><b>{t.name}</b><small>{t.dates[0]} · {t.riders.length} 人</small><small>{id}</small></span></button>)}</div>
 <OrderDetail key={active.id} item={active} state={state}/></div>}
 </div></div>
}
function OrderDetail({item,state}:{item:Item,state:ReturnType<typeof useTickets>}){
 const {id,t}=item,{changes,set,logs,log}=state
 const [pending,prepare]=useState<{key:string,kind:string}>(),[input,type]=useState(''),[feedback,tell]=useState('')
 const data=quote(t)
 const tickets=data.legs.flatMap(l=>l.rides.flatMap(r=>t.riders.map(name=>{
  const key=[id,r.key,name].join('/')
  const current=changes[key]??{code:r.code,start:r.start,end:r.end,price:r.fare,refunded:false}
  return {name,key,r,l,current}
 })))
 const target=tickets.find(x=>x.key===pending?.key)
 const change=pending?.kind==='改签'
 const option=target?.r.options[target.r.code===target.r.options[2].code?0:2]
 const price=target?.current.price??0
 const fee=change?0:Math.round(price*.05*2)/2
 const delta=change?option!.fare-price:fee-price
 const amount=(delta>0?'需补 ¥':'应退 ¥')+Math.abs(delta)
 const effect=target&&target.name+' · '+target.l.date+' · '+target.current.code+(change?' → '+option!.code+'（'+clock(option!.start)+' 开，¥'+option!.fare+'）':' 退票')+' · '+amount
 function clear(){prepare(undefined);type('')}
 return <div className="sxDetail">
 <div className="sxHero"><img src={cityImage(pathOf(t)[1])?.src} alt=""/><div><small>模拟订单　{ id }</small><h2>{t.name}</h2>
 {pathOf(t).join(' → ')}　·　{seats[t.seat]}　·　原票总额 ¥{data.total}</div></div>
 <section className="sxBox"><h3><Tickets/>乘车明细 <small>{tickets.length} 张票 · 按人、按段办理</small></h3>
 {tickets.map(({key,current:c,r,l,name})=>{
 const past=l.date<today
 return <div key={key} className="sxTicket">
 <div><b>{name}　{c.code}</b><small>{l.date} · {clock(c.start)} – {clock(c.end)}</small></div>
 <div>{r.stations[0]} <ArrowRight/> {r.stations.at(-1)}<small>{c.refunded?'已退票':past?'已乘车':changes[key]?'已改签':'已出票'}</small></div>
 <b>¥{c.price}</b>
 <div>{!past&&!c.refunded&&['改签','退票'].map(kind=><button key={kind} disabled={kind==='改签'&&(!!changes[key]||l.rides.length>1)} onClick={()=>{prepare({key,kind});tell('');type('')}}>{kind}</button>)}</div></div>})}
 {target&&<form key={target.key+pending!.kind} className="sxQuote" onSubmit={e=>{
 e.preventDefault()
 if(!/^确认(模拟)?(退票|改签)[。！!]?$/.test(input.trim())||!input.includes(pending!.kind)){tell('未办理，请核对本次操作并明确确认。');return}
 const value=change?{price:option!.fare,code:option!.code,start:option!.start,end:option!.end,refunded:false}:{...target.current,refunded:true}
 set({...changes,[target.key]:value});log([{id,msg:effect!},...logs]);clear();tell('模拟'+pending!.kind+'已完成，其他票据保持不变。')
 }}>
 <b>{effect}</b><p>原票 ¥{price} · {change?'模拟改签费 ¥0':'示例费率 5%，按半元取整，手续费 ¥'+fee}。只影响这一张票，无真实支付。</p>
 <div className="sxLine"><input autoFocus aria-label="确认操作" placeholder={'输入“确认'+pending!.kind+'”'} value={input} onChange={e=>type(e.target.value)}/><button type="button" onClick={()=>{clear();tell('已取消，票据未变。')}}>取消</button><button className="sxBlue">发送</button></div></form>}
 <p aria-live="polite">{feedback}</p></section>
 <section className="sxBox"><h3><History/>操作记录</h3>{logs.filter(x=>x.id===id).map((x,i)=><p key={i}>{x.msg}</p>)}<p><TrainFront/> 模拟出票 · {tickets.length} 张 · ¥{data.total}</p></section>
 </div>
}
