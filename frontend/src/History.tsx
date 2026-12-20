import type {Trip} from './planner/model'
import {MoreHorizontal,SquarePen,Trash2} from 'lucide-react'
import {useState} from 'react'
import type {Turn} from './services/demo'
import {routes,type Route} from './services/routes'

export type Entry={
  trip?:Trip,key:number,title:string,group:string|null,q:string,turns?:Turn[],route?:Route,id?:number,num?:number,mode?:number,draft?:string,serverId?:string,updatedAt?:string
}
export type HistoryStatus={text:string,retry?:()=>void}
export const seeds:Entry[]=[
  {key:-1,title:'武汉至上海周末旅行',group:'今天',q:routes[0].prompt},
  {key:-2,title:'学生优惠票购买指南',group:'今天',q:'学生票怎么买？'},
  {key:-3,title:'成都到重庆出行规划',group:'昨天',q:routes[2].prompt},
  {key:-4,title:'北京至西安方案对比',group:'过去七天',q:routes[1].prompt+'请对比三套方案。'}
]
type Props={entries:Entry[],active:number,open:(entry:Entry)=>void,edit:(entry:Entry,action:string)=>void,status?:HistoryStatus}
export function History({entries,active,open,edit,status}:Props){
 const [menu,setMenu]=useState<number>()
 return <section className="recents" onKeyDown={e=>{if(e.key==='Escape')setMenu(undefined)}} onBlur={e=>{
   if(!e.currentTarget.contains(e.relatedTarget))setMenu(undefined)
 }}>
  {['今天','昨天','过去七天'].map(group=>{
    const rows=entries.filter(e=>e.group===group)
    return rows.length>0&&<div key={group}><label>{group}</label>
      {rows.map(e=><div key={e.key}>
        <div className={'historyRow'+(active===e.key?' active':'')}>
          <button className="history" onClick={()=>{setMenu(undefined);open(e)}}>{e.title}</button>
          <button className="more" aria-expanded={menu===e.key} aria-label={'管理'+e.title} onClick={()=>setMenu(menu===e.key?undefined:e.key)}><MoreHorizontal/></button>
        </div>
        {menu===e.key&&<div className="historyActions">
          {['重命名','删除'].map(a=><button key={a} onClick={()=>{setMenu(undefined);edit(e,a)}}>{a==='删除'?<Trash2/>:<SquarePen/>}{a}</button>)}
        </div>}
      </div>)}
    </div>
  })}
  {entries.length===0&&status&&<div className="historyStatus" role="status"><p>{status.text}</p>{status.retry&&<button onClick={status.retry}>重试</button>}</div>}
 </section>
}
