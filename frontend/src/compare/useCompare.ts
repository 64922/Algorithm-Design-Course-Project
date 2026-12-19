import {useState} from 'react'
import {clock,duration,type Trip} from '../planner/model'
import {layout,rank,measure,fixture,explain} from './rank'

export function useCompare(){
 const [style,setStyle]=useState(layout??'C'),[wide,expand]=useState(false),[width,resize]=useState(64)
 const [scene,setScene]=useState(0),[variant,setVariant]=useState(0)
 const [detail,details]=useState(true),[score,scores]=useState(false)
 const [mix,mixing]=useState<number[]>([]),[locks,lock]=useState<number[]>([])
 const [session,bind]=useState(-1)
 function reset(i:number,j:number,key:number){
  const t=fixture(i,j)
  bind(key);setScene(i);setVariant(j);expand(false);resize(64);details(true);scores(i===3)
  mixing(i===4?[0,1]:[]);lock(i===4?[0]:[])
  return {t,...explain(t,rank(t,i,j))}
 }
 function clearSelection(){mixing([]);lock([])}
 function view(t:Trip,key:number){
  const attached=session===key
  const r=rank(t,attached?scene:-1,attached?variant:0)
  const {rows,error}=r
  const current=(!layout||attached)&&mix.length===t.dates.length&&mix.every(i=>rows[i])?mix:[]
  const custom=current.length?measure({...t,confirmed:false,choices:current.flatMap((n,i)=>{
   const source=rows[n]
   return source.legs[i].rides.map(x=>source.plan.choices[x.key])
  })}):null
  const problem=custom&&(custom.invalid||(custom.left!==null&&custom.left<0?'超出预算 ¥'+(-custom.left):''))
  function select(segment:number,n:number){
   if(!locks.includes(segment))mixing(t.dates.map((_,i)=>i===segment?n:current[i]??0))
  }
  const cancel=clearSelection
  function adoption(plan:Trip){
   const x=measure(plan)
   return {plan,a:'已采用 **'+x.legs.flatMap(l=>l.rides.map(v=>v.code)).join(' → ')+'**，合计 **¥'+x.total+'**，全程 '+duration(x.minutes)+'。已同步至行程画布。'}
  }
  function interpret(q:string):{a:string,plan?:Trip}|undefined{
   if(/重试|重新查询/.test(q)&&(r.pending||r.failed)){
    setVariant(4)
    return {a:'模拟查询已恢复。'+explain(t,rank(t,scene,4)).a}
   }
   if(/为什么|评分|打分/.test(q)&&!error){
    scores(true)
    return {a:'第一套综合得分 **'+rows[0].score.toFixed(1)+'** 分。已展开五项得分，可按权重核对每项贡献。'}
   }
   if(/不要选|别选|不采用|不喜欢/.test(q))return {a:'已保留原行程，请告诉我想调整的条件。'}
   if(!/第[一二三四1234]|组合|最便宜|最快|采用|经济优先|时间优先|综合推荐|锁定/.test(q))return
   if(error)return {a:error}
   const ord=[...q.matchAll(/第([一二三四1234])/g)].map(m=>'一二三四'.indexOf(m[1])>=0?'一二三四'.indexOf(m[1]):+m[1]-1)
   const n=ord[0]??rows.findIndex(o=>o.tags.includes(/便宜|经济/.test(q)?1:/最快|时间/.test(q)?2:0))
   if(!rows[n])return {a:'当前仅有 '+rows.length+' 套，请按画布中的编号选择。'}
   if(/采用组合|选组合/.test(q))return custom&&!problem?adoption(custom.plan):{a:problem||'请先指定要组合的行程段。'}
   if(/组合|去程|返程|锁定/.test(q)&&!/不要太晚|别太晚/.test(q)){
    if(t.dates.length<2)return {a:'当前行程只有一段，无法拆分组合。'}
    const next=t.dates.map((_,i)=>current[i]??0)
    const last=next.length-1
    if(ord.length>1&&!rows[ord[1]])return {a:'请按画布中现有的编号选择。'}
    if(ord.length>1){
     const reverse=q.indexOf('返程')>=0&&q.indexOf('返程')<q.indexOf('去程')
     next[reverse?last:0]=n;next[reverse?0:last]=ord[1]
    }else if(/去程|返程/.test(q))next[q.includes('返程')?last:0]=n
    else return {a:'请说明去程和返程分别采用第几套。'}
    if(locks.some(i=>next[i]!==current[i]))return {a:'需要替换的行程段已锁定，请先解锁。'}
    mixing(next)
    if(q.includes('锁定'))lock([...new Set([...locks,q.includes('返程')?last:0])])
    const x=measure({...t,choices:next.flatMap((k,i)=>rows[k].legs[i].rides.map(v=>rows[k].plan.choices[v.key]))})
    return {a:'已组合，合计 **¥'+x.total+'**，用时 '+duration(x.minutes)+'。'+(x.invalid||(x.left!==null&&x.left<0?'超出预算 ¥'+(-x.left):'原方案还在，可以继续比较或回复“采用组合”。'))}
   }
   if(/不要太晚|别太晚/.test(q)){
    const last=rows[n].legs.at(-1)!.rides.at(-1)!
    return {a:'第'+'一二三'[n]+'套'+(t.dates.length>1?'返程':'')+(last.end>=1440?'次日':'')+clock(last.end)+' 抵达。这个时间可以吗？如果合适，请回复“采用第'+'一二三'[n]+'套”。'}
   }
   if(/选|采用|就要|就用|就第|用第/.test(q))return adoption(rows[n].plan)
   return {a:'第'+'一二三'[n]+'套合计 ¥'+rows[n].total+'，用时 '+duration(rows[n].minutes)+'。'}
  }
  return {r,current,custom,problem,select,cancel,adoption,interpret}
 }
 return {style,setStyle,wide,expand,width,resize,scene,variant,detail,details,score,scores,locks,lock,reset,view,clearSelection,
  retry:()=>setVariant(4)}
}
export type Comparison=ReturnType<typeof useCompare>
