import {Fragment,type ReactNode} from 'react'
import {Star,Wallet,Clock3,ArrowLeft,Maximize2,Minimize2,ChevronDown,Lock,Unlock,RotateCcw,GitCompareArrows,ChartNoAxesColumn,TrainFront,TriangleAlert} from 'lucide-react'
import {dateLabel,duration,clock,origin,seats,quote,type Trip} from '../planner/model'
import {cases,scenes,dimensions,labels,type Option} from './rank'
import type {Comparison} from './useCompare'
import './compare.css'

export function Review({c,launch}:{c:Comparison,launch:(i:number,j:number)=>void}){
 return <div className="planTools cpTools">
 {['A','B','C'].map((v,i)=><button key={v} aria-pressed={v===c.style} onClick={()=>c.setStyle(v)}>{v} {['纵览','矩阵','组合视图'][i]}</button>)}
 <select aria-label="对比场景" value={c.scene} onChange={e=>launch(+e.target.value,0)}>
 {scenes.map((s,i)=><option key={i} value={i}>0{i+1}　{s}</option>)}</select>
 {!!cases[c.scene].length&&<select aria-label="场景条件" value={c.variant} onChange={e=>launch(c.scene,+e.target.value)}>
 {cases[c.scene].map((s,i)=><option key={i} value={i}>{s}</option>)}
 {c.variant===4&&<option value={4}>已恢复</option>}</select>}
 <button title="重置对比场景" onClick={()=>launch(c.scene,c.variant===4?0:c.variant)}><RotateCcw/></button></div>
}
function Bar({value}:{value:number}){
 return <svg className="cpBar" width="100%" height="5" aria-hidden><rect width="100%" height="5" rx="2.5" fill="#eaf0f7"/><rect width={value+'%'} height="5" rx="2.5" fill="currentColor"/></svg>
}
function band(o:Option,i:number,rows:Option[]){
 const legs=rows.map(x=>x.legs[i])
 const start=Math.min(...legs.map(l=>l.rides[0].start)),end=Math.max(...legs.map(l=>l.rides.at(-1)!.end))
 const x=(v:number)=>3+94*(v-start)/(end-start)+'%'
 const leg=o.legs[i],first=leg.rides[0],last=leg.rides.at(-1)!
 return <>
 <div className="cpLine cpTime"><b>{clock(first.start)}</b><span>{duration(last.end-first.start)}</span><b>{clock(last.end)}{last.end>=1440&&<sup>+1</sup>}</b></div>
 <svg width="100%" height="16" aria-label={'本段时间轴 '+clock(start)+' 至 '+clock(end)} role="img">
 <path d="M0 8H10000" stroke="#dfe6f0" strokeWidth="2"/>
 {leg.rides.map((v,j)=><Fragment key={j}>
 {j>0&&<line x1={x(first.end)} x2={x(v.start)} y1="8" y2="8" stroke="currentColor" strokeDasharray="2 3" strokeWidth="2"/>}
 <line x1={x(v.start)} x2={x(v.end)} y1="8" y2="8" stroke="currentColor" strokeWidth="4"/>
 {[v.start,v.end].map(m=><circle key={m} cx={x(m)} cy="8" r="3" stroke="currentColor" strokeWidth="2" fill="white"/>)}
 </Fragment>)}
 </svg>
 <div className="cpLine"><span>{first.stations[0]}</span><span>{last.stations.at(-1)}</span></div>
 {leg.rides.map((v,j)=><Fragment key={j}>
 {j>0&&<div>{v.stations[0]} {clock(first.end)}–{clock(v.start)} · 等 {leg.gap} 分</div>}
 <div className="cpLine cpStock"><strong>{v.code}</strong> {seats[o.plan.seat]} · 余 {v.available} 张 <span>¥{v.fare}/人</span></div>
 </Fragment>)}
 </>
}
export function Compare({c,t,id,back,adopt}:{c:Comparison,t:Trip,id:number,back:()=>void,adopt:(t:Trip)=>void}){
 const {r,current,custom,problem,select,cancel}=c.view(t,id)
 const {rows,error}=r
 const list=c.style==='A',matrix=c.style==='B'
 const max=Math.max(...rows.map(o=>o.total)),budget=quote(t).budget
 const cities=[origin(t),...quote(t).legs.map(l=>l.city)]
 const resize=(v:number)=>c.resize(Math.min(70,Math.max(50,v)))
 function title(o:Option,n:number){
  return <div className="cpTitle"><strong>0{n+1}</strong>
   {(o.tags.length?o.tags:[3]).map(k=>{const Icon=[Star,Wallet,Clock3,TrainFront][k]
    return <b key={k} data-tone={k}><Icon/>{labels[k]??'备选方案'}</b>})}</div>
 }
 function price(o:Option){
  return <div className="cpPrice"><div className="cpLine"><strong data-best={o.tags.includes(1)}>¥{o.total}</strong><span>人均 ¥{o.total/t.riders.length}</span></div>
   <Bar value={100*o.total/(budget??max)}/>
   {budget!==null&&<small>预算剩余 ¥{o.left} · 已用 {Math.round(100*o.total/budget)}%</small>}</div>
 }
 function time(o:Option){
  return <div className="cpLine cpDuration"><strong data-best={o.tags.includes(2)}>{duration(o.minutes)}</strong><span>{o.transfers?'换乘 '+o.transfers+' 次':'全程直达'}</span></div>
 }
 function action(o:Option){
  return <button className="cpUse" disabled={!!error} onClick={()=>adopt(o.plan)}>采用此方案</button>
 }
 function score(o:Option){
  return <div className="cpScore"><div className="cpLine"><b>综合得分</b><strong>{o.score.toFixed(1)} / 100</strong></div>
   {o.u.map((v,i)=><div className="cpDim" key={i}><span>{dimensions[i]}</span><Bar value={100*v}/>{(v*r.w[i]).toFixed(1)} / {r.w[i]}</div>)}</div>
 }
 function leg(o:Option,i:number,n:number){
  const active=current[i]===n,locked=c.locks.includes(i)
  return <div className="cpLeg">{band(o,i,rows)}
  {t.dates.length>1&&!error&&<div className="cpPick">
   <button disabled={locked&&!active} aria-pressed={active} onClick={()=>select(i,n)}>{active?'已选此段':current.length?'换为此段':'选入组合'}</button>
   {active&&<button title={locked?'解锁此段':'锁定此段'} onClick={()=>c.lock(locked?c.locks.filter(k=>k!==i):[...c.locks,i])}>{locked?<Lock/>:<Unlock/>}</button>}
  </div>}</div>
 }
 function caption(i:number){
  return <div className="cpCaption"><b>{t.dates.length===2?(i?'返程':'去程'):'第 '+(i+1)+' 段'}　{cities[i]} → {cities[i+1]}</b>{dateLabel(t.dates[i])}</div>
 }
 function cols(fn:(o:Option,i:number)=>ReactNode){
  return <div className="cpCols" style={{gridTemplateColumns:'repeat('+rows.length+',minmax(0,1fr))'}}>
   {rows.map((o,i)=><div className="cpCell" key={o.id} data-tone={o.tags[0]??3}>{fn(o,i)}</div>)}</div>
 }
 return <aside className={'cp cp'+c.style} style={{width:c.wide?'100%':c.width+'%'}}>
 {!c.wide&&<div className="grip" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="调整对比宽度" aria-valuenow={Math.round(c.width)}
 onPointerDown={e=>e.currentTarget.setPointerCapture(e.pointerId)}
 onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))resize((innerWidth-e.clientX)/(innerWidth-72)*100)}}
 onKeyDown={e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight')resize(c.width+(e.key==='ArrowLeft'?2:-2))}}/>}
 <div className="cpHead"><button title="返回行程" onClick={back}><ArrowLeft/></button><h2>方案对比</h2>
 <span>{t.riders.length} 人 · {seats[t.seat]}{budget!==null?' · 预算 ¥'+budget:''}</span>
 <div className="grow"/><button title={c.wide?'恢复分栏':'展开对比'} onClick={()=>c.expand(!c.wide)}>{c.wide?<Minimize2/>:<Maximize2/>}</button></div>
 <div className="cpScroll" key={c.style}>
 <div className="cpWrap">
 <div className="cpOptions"><b>{cities.join(' → ')}</b><div className="grow"/>
 <button aria-expanded={c.score} onClick={()=>c.scores(!c.score)}><ChartNoAxesColumn/>为什么推荐<ChevronDown/></button>
 <button aria-expanded={c.detail} onClick={()=>c.details(!c.detail)}>分段详情<ChevronDown/></button></div>
 {error&&<div className="cpWarn" aria-live="polite"><TriangleAlert/>{error}
 {(r.pending||r.failed)?<button onClick={c.retry}>重试</button>:<button onClick={back}>检查行程</button>}</div>}
 {!!rows.length&&<>
 <div className="cpNote">{r.condition+(rows.length===1?'　·　仅一套推荐，已按时间、预算及余票筛选。':'　·　共 '+r.count+' 个可行组合，展示 '+rows.length+' 套')}　·　耗时含换乘，不含游玩停留</div>
 {c.score&&<div className="cpWhy">在 {r.count} 个可行组合中，{r.front} 个不被其他组合全面超越。价格和耗时按候选范围换算，越低越好。时间按出发偏好计分，换乘便利按 1 ÷（1 + 换乘次数）计分。无额外车型偏好，席别一致。各项显示得分 / 权重。</div>}
 {list?rows.map((o,n)=><article key={o.id} data-tone={o.tags[0]??3}>
 <div className="cpLine">{title(o,n)}{action(o)}</div>
 <div className="cpPair">{price(o)}{time(o)}</div>
 {c.score&&score(o)}
 {c.detail&&<div className="cpSegment">{o.legs.map((l,i)=><div key={i}>{caption(i)}{leg(o,i,n)}</div>)}</div>}
 </article>):<>
 {matrix?<div className="cpMatrix">
 {cols(title)}{cols(price)}{cols(time)}{cols(action)}
 </div>:cols((o,n)=><article>{title(o,n)}{price(o)}{time(o)}{action(o)}</article>)}
 {c.score&&cols(score)}
 {c.detail&&t.dates.map((d,i)=><section key={i}>{caption(i)}{cols((o,n)=>leg(o,i,n))}</section>)}
 </>}
 </>}
 </div></div>
 {custom&&!error&&<div className="cpDock"><GitCompareArrows/><div><b>我的组合　¥{custom.total} · {duration(custom.minutes)}</b>
 <div>{problem||custom.legs.map((l,i)=>l.rides.map(v=>v.code).join('/')+'（0'+(current[i]+1)+'）').join(' → ')}</div></div>
 <div className="grow"/><button onClick={cancel}>取消组合</button><button className="primary" disabled={!!problem} onClick={()=>adopt(custom.plan)}>采用组合</button></div>}
 </aside>
}
