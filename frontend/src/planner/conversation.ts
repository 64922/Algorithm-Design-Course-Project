import type {Branch,Context} from '../services/dialogue'
import type {Turn} from '../services/demo'
import {alternatives,day,routesFor,description,people,preferences,prompt,quote,summary,type Trip} from './model'

export const planScene=Number(location.pathname.match(/\/Plan-([1-7])\.html$/)?.[1]??0)
export function openPlan(trip:Trip,reopen=false):Branch{
 const context={trip,id:0,num:trip.riders.length,mode:1}
 return {context,turns:[{q:reopen?'继续编辑已保存的「'+trip.name+'」':prompt(trip),a:description(trip),before:context,steps:['整理出行条件','检查时间与模拟余票','汇总费用']}]}
}
export const confirmation=/^确认(模拟)?(购票|买票|订票)[。！!]?$/
export function planReply(q:string,before:Context,previous:Turn[]):Branch{
 const original=before.trip!
 let trip={...original,confirmed:false}
 let mode=before.mode,a=''
 const booking=/购票|买票|订票|买.*车票/.test(q)&&!/不买|不要|取消|别买|别订|不订/.test(q)
 const confirming=confirmation.test(q)
 const cost=quote(original)
 if(confirming){
   a=original.confirmed?'请先重新核对行程，再发送确认。':'当前没有待确认的购票请求。请先说明要购买哪段行程。'
 }else if(booking){
   if(cost.invalid||cost.left!==null&&cost.left<0)a='这份计划存在时间、余票或预算冲突，请先调整后再确认。'
   else{
     trip.confirmed=true
     a='请核对整份行程。\n\n'+summary(original).replaceAll('\n','  \n')+'\n\n如同意为以上人员办理全部行程，请回复“确认模拟购票”。仅生成本次打开有效的本地模拟订单。'
   }
 }else if(/比较|对比/.test(q)){
   mode=2
   a='以下为可选车次组合，超预算的组合仅供参考。\n\n'+alternatives(trip).map(o=>'- '+o.label+'　¥'+o.total).join('\n')
 }else{
   const n=q.match(/([1-5一二两三四五])\s*个?人/)?.[1]
   const b=q.replace(/两千|二千/g,'2000').replace(/一千五百/g,'1500').match(/预算[^\d]{0,6}(\d+)|([0-9]+)\s*元/)
   const pos=['第一个','第二个','第三个'].findIndex(v=>q.includes(v))
   const pref=pos>=0?alternatives(trip)[pos]?.plan.preference??-1:preferences.findIndex(p=>q.includes(p))
   if(/增加一(个)?人|多一(个)?人|加一(个)?人/.test(q)){
     if(trip.riders.length<people.length)trip.riders=[...trip.riders,people.find(person=>!trip.riders.includes(person))!]
     else a='当前最多支持五人。'
   }else if(n)trip.riders=people.slice(0,Number(n)||'一二三四五'.indexOf(n==='两'?'二':n)+1)
   if(b)trip.budget=Number(b[1]||b[2])
   if(/取消预算|不限预算/.test(q))trip.budget=null
   if(/人均|单人预算/.test(q))trip.perPerson=true
   if(/总预算|全程预算/.test(q))trip.perPerson=false
   if(/一等座|二等座/.test(q))trip.seat=q.includes('一等座')?1:0
   if(pref>=0){trip.preference=pref;trip.choices=trip.choices.map(()=>pref)}
   if(/推迟一(个星期|周)|延后一(个星期|周)/.test(q))trip.dates=trip.dates.map(d=>day(d,7))
   if(/多停留一天|多住一天/.test(q)){
     const stop=routesFor(trip).findIndex(l=>q.includes(l.city))
     if(stop>=0&&stop<trip.dates.length-1)trip.dates=trip.dates.map((d,i)=>i>stop?day(d,1):d)
     else a='请指定行程中需要延长停留的中间城市。'
   }
   if(/推迟一天|延后一天|提前一天/.test(q))trip.dates=trip.dates.map(d=>day(d,q.includes('提前')?-1:1))
   const date=q.match(/(\d{4}-\d\d-\d\d)/)?.[1]
   if(date&&Number.isFinite(Date.parse(date))&&day(date,0)===date){
     if(/返程|返回/.test(q)&&trip.dates.length>1)trip.dates=[...trip.dates.slice(0,-1),date]
     else trip.dates=trip.dates.map(d=>day(d,(Date.parse(date)-Date.parse(trip.dates[0]))/86400000))
   }
   if(/换.*车|改乘|换.*班/.test(q)){
     const k=q.includes('返程')?trip.choices.length-1:0
     trip.choices=trip.choices.map((v,i)=>k===i?(v+1)%3:v)
   }
   const issue=quote(trip).invalid
   if(issue){a=issue+'，已保留原行程。';trip={...original,confirmed:false}}
   else if(a)trip={...original,confirmed:false}
   else if(JSON.stringify(trip)===JSON.stringify({...original,confirmed:false}))a=summary(trip).replaceAll('\n','  \n')+'\n\n可以调整人数、预算、席别和日期，例如“行程推迟一天”。'
   else{a=description(trip);mode=1}
 }
 return {turns:[...previous,{q,a,before,steps:['核对当前计划','整理模拟结果']}],context:{...before,mode,trip,num:trip.riders.length}}
}
