import {sample,quote,duration,clock,prompt,type Trip} from '../planner/model'

export const layout=location.pathname.match(/Compare-([ABC])\.html$/)?.[1]
export const scenes=['双人往返','单程取舍','多城市旅行','评分与换乘','分段组合','少量方案','条件与异常']
export const cases=[[],['成渝日间','京西夜行'],[],[],[],['两套','一套'],['预算不足','时间冲突','余票待核实','查询失败']]
export function fixture(i:number,j:number){
 return sample([1,j?6:0,2,3,4,0,j?1:5][i])
}
export const dimensions=['总价','总耗时','时间匹配','换乘便利','车型与席别']
const weights=[[35,30,15,15,5],[60,15,10,10,5],[15,55,15,10,5]]
export const labels=['综合推荐','经济优先','时间优先']
export function measure(plan:Trip){
 const data=quote(plan)
 const minutes=data.legs.reduce((sum,l)=>sum+l.rides.at(-1)!.end-l.rides[0].start,0)
 const transfers=data.legs.reduce((sum,l)=>sum+l.rides.length-1,0)
 const start=data.legs[0].rides[0].start
 const invalid=data.invalid||(data.legs.some(l=>l.gap!==null&&l.gap>180)?'换乘超过 180 分钟':'')
 return {...data,invalid,plan,minutes,transfers,start,id:plan.choices.join('-')}
}
export function rank(t:Trip,scene:number,variant:number){
 const limit=scene===5?(variant?428:492):scene===6&&variant===1?390:null
 const pending=scene===6&&variant===2,failed=scene===6&&variant===3
 const morning=scene>=0&&t.scene!==6&&limit===null
 const combos=quote(t).legs.flatMap(l=>l.rides).reduce<number[][]>((sets,r)=>
  sets.flatMap(row=>r.options.map((_,i)=>[...row,i])),[[]])
 const valid=combos.map(choices=>measure({...t,choices,confirmed:false})).filter(x=>!x.invalid)
 const timely=valid.filter(x=>limit===null||x.start<=limit)
 const feasible=timely.filter(x=>x.left===null||x.left>=0)
 const floor=Math.min(...timely.map(x=>x.total))
 const earliest=Math.min(...valid.map(x=>x.start))
 const error=!valid.length?'日期、换乘或余票不满足要求，请返回行程检查。':
 !timely.length?'最早 '+clock(earliest)+' 出发，比限定的 '+clock(limit!)+' 晚 '+(earliest-limit!)+' 分钟。是否调整最晚出发时间？':
 !feasible.length?'最低总价 ¥'+floor+'，还差 ¥'+(floor-timely[0].budget!)+'。是否调整预算？':
 pending?'暂时无法核实余票，待核实车次未参与推荐。':
 failed?'更新失败，保留上次结果供参考。重试成功后才能采用。':''
 const w=weights[t.preference]
 function utility(values:number[]){
  const low=Math.min(...values),high=Math.max(...values)
  return (v:number)=>high===low?1:(high-v)/(high-low)
 }
 const price=utility(feasible.map(x=>x.total)),time=utility(feasible.map(x=>x.minutes))
 const all=(pending?[]:feasible).map(x=>{
  const u=[price(x.total),time(x.minutes),Number(!morning||x.start>=480&&x.start<540),1/(1+x.transfers),1]
  return {...x,u,score:u.reduce((s,v,i)=>s+v*w[i],0),tags:[] as number[]}
 }).sort((a,b)=>b.score-a.score||a.id.localeCompare(b.id))
 const front=all.filter(a=>!all.some(b=>b.u.every((v,i)=>v>=a.u[i])&&b.u.some((v,i)=>v>a.u[i])))
 const rows:typeof all=[]
 if(all.length){
  const winners=[front[0],...(['total','minutes'] as const).map(k=>[...all].sort((a,b)=>a[k]-b[k])[0])]
  winners.forEach((o,i)=>{o.tags.push(i);if(!rows.includes(o))rows.push(o)})
  for(const o of front)if(rows.length<3&&!rows.includes(o))rows.push(o)
 }
 const condition=limit!==null?'最晚 '+clock(limit)+' 出发':morning?'偏好 08:00–09:00 出发':scene<0?'不限出发时段':'晚间出发'
 return {rows,w,error,pending,failed,condition,limit,count:all.length,front:front.length}
}
export type Results=ReturnType<typeof rank>
export type Option=Results['rows'][number]
export function explain(t:Trip,r:Results){
 const {rows,error,condition}=r
 const q=prompt(t)+' '+condition+'，帮我比较一下。'
 if(error)return {q,a:error}
 const best=rows[0],cheap=rows.find(o=>o.tags.includes(1))!,fast=rows.find(o=>o.tags.includes(2))!
 const a=(rows.length===1?'只有一套符合当前条件的推荐。':'我建议选 **第一套**。')+
  '首班 '+clock(best.start)+' 出发，'+t.riders.length+' 人合计 **¥'+best.total+'**，路上共 '+duration(best.minutes)+'。'+
  (cheap!==best?'\n\n选第'+'一二三'[rows.indexOf(cheap)]+'套能省 **¥'+(best.total-cheap.total)+'**，'+
   (cheap.minutes>best.minutes?'多花 '+duration(cheap.minutes-best.minutes):'但出发时间不同')+'。':'这也是最低价。')+
  (fast!==best?'第'+'一二三'[rows.indexOf(fast)]+'套最快，'+(best.minutes>fast.minutes?'节约 **'+duration(best.minutes-fast.minutes)+'**':'用时相同')+'，多付 ¥'+(fast.total-best.total)+'。':'这也是用时最短的方案。')+
  (best.legs.length>1&&rows.length>1?'\n\n也可以把不同方案组合起来。告诉我每段想坐哪一班就行。':'')
 return {q,a}
}
