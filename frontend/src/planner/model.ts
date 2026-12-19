import {routes,type Route} from '../services/routes'

export const names=['单人单程','双人往返','多城市旅行','同站换乘','条件编辑','预算冲突','经停与换车']
export const people=['本人','小林','小周','小陈','小杨']
export const preferences=['综合推荐','经济优先','时间优先']
export const seats=['二等座','一等座']
export const day=(date:string,offset:number)=>new Date(Date.parse(date)+offset*86400000).toISOString().slice(0,10)
export function dateLabel(date:string){
 const d=new Date(date)
 return (d.getUTCMonth()+1)+'月'+d.getUTCDate()+'日 周'+'日一二三四五六'[d.getUTCDay()]
}
export function clock(m:number){
 return [Math.floor(m/60)%24,m%60].map(n=>String(n).padStart(2,'0')).join(':')
}
export function duration(m:number){
 return (m>=60?Math.floor(m/60)+'小时':'')+(m%60?m%60+'分':'')
}
function ride(stations:string[],code:string,start:number,minutes:number,fare:number){
 return {stations,code,start,minutes,fare}
}
type Ride=ReturnType<typeof ride>
type Leg={city:string,offset:number,rides:Ride[]}
const sh=routes[0].stations
const round:Leg[]=[
 {city:'上海',offset:0,rides:[ride(sh,'G102',492,258,336)]},
 {city:'武汉',offset:1,rides:[ride([...sh].reverse(),'G207',970,262,336)]}
]
const journeys:Leg[][]=[
 [{city:'重庆',offset:0,rides:[ride(routes[2].stations,'G8501',492,102,154)]}],
 round,
 [{city:'南京',offset:0,rides:[ride(sh.slice(0,3),'G128',505,180,192)]},
  {city:'杭州',offset:1,rides:[ride(routes[4].stations,'G7301',571,85,117)]},
  {city:'上海',offset:3,rides:[ride(['杭州东','嘉兴南','上海虹桥'],'G7540',825,58,73)]},
  {city:'武汉',offset:4,rides:round[1].rides}],
 [{city:'上海',offset:0,rides:[ride(sh.slice(0,3),'G128',505,180,192),ride(sh.slice(2),'G7163',730,94,156)]}],
 round,round,
 [{city:'西安',offset:0,rides:[ride(routes[1].stations,'D405',1195,331,515)]}]
]
export type Trip={
 route?:Route,scene:number,name:string,dates:string[],riders:string[],budget:number|null,perPerson:boolean,
 seat:number,preference:number,choices:number[],confirmed?:boolean
}
export function sample(scene:number):Trip{
 const date='2027-06-19'
 return {scene,name:['成渝单程','上海周末行','江南三城旅行','南京南换乘','周末出行调整','上海预算规划','西安夜行'][scene],
  dates:journeys[scene].map(l=>day(date,l.offset)),riders:scene===0?['本人']:people.slice(0,2),
  budget:[null,1500,2100,800,1800,900,1250][scene],perPerson:false,seat:0,preference:0,
  choices:journeys[scene].flatMap(l=>l.rides.map(()=>0))}
}
export function routeTrip(route:Route,num:number,preference:number,single=false):Trip{
 const base=sample(1)
 return {...base,route,name:route.from+'至'+route.to+(single?'单程':'周末往返'),
  dates:base.dates.slice(0,single?1:2),riders:people.slice(0,num),preference,
  choices:single?[preference]:[preference,preference]}
}
export function routesFor(t:Trip):Leg[]{
 if(!t.route)return journeys[t.scene]
 const {stations,from,to,options,back}=t.route
 const o=options[0]
 return [
  {city:to,offset:0,rides:[ride(stations,o.train,o.start,o.minutes,o.price)]},
  {city:from,offset:1,rides:[ride([...stations].reverse(),back.train,970,back.minutes,o.price)]}
 ].slice(0,t.dates.length)
}
export function origin(t:Trip){return t.route?.from??['成都','武汉','武汉','武汉','武汉','武汉','北京'][t.scene]}
export function destinations(t:Trip){
 return routesFor(t).map(l=>l.city).filter(c=>c!==origin(t))
}
// 三种模拟车次按同一组规则换算。仅用于工作台原型，不能作实际车次查询。
function variants(r:Ride,t:Trip){
 if(t.route){
   const back=r.code===t.route.back.train
   return t.route.options.map((o,i)=>{
     const start=back?r.start:o.start,minutes=back?r.minutes:o.minutes
     return {...r,code:back&&i===0?r.code:back?'G'+(Number(r.code.slice(1))+100*i):o.train,
       start,minutes,end:start+minutes,fare:Math.round(o.price*(t.seat?1.6:1)),available:8}
   })
 }
 return [0,1,2].map(i=>{
   const start=r.start+[0,-64,53][i]
   const minutes=r.minutes+[0,Math.round(r.minutes*.326),-Math.round(r.minutes*.097)][i]
   const fare=Math.round(r.fare*[1,.836,1.098][i]*(t.seat?1.6:1))
   const code=i?['','D','G'][i]+(Number(r.code.slice(1))+[0,104,206][i]):r.code
   return {...r,start,minutes,fare,code,end:start+minutes,available:i===2?4:8}
 })
}
export function quote(t:Trip){
 let cursor=0
 const legs=routesFor(t).map((leg,index)=>{
   const rides=leg.rides.map(r=>{
     const key=cursor++,options=variants(r,t)
     return {...options[t.choices[key]],options,key}
   })
   const gap=rides.length===2?rides[1].start-rides[0].end:null
   return {index,date:t.dates[index],city:leg.city,rides,gap,cost:rides.reduce((s,r)=>s+r.fare,0)*t.riders.length}
 })
 const total=legs.reduce((s,l)=>s+l.cost,0)
 const budget=t.budget===null?null:t.budget*(t.perPerson?t.riders.length:1)
 const left=budget===null?null:budget-total
 const rides=legs.flatMap(l=>l.rides)
 const invalid=legs.some(l=>l.gap!==null&&l.gap<30)?'换乘不足 30 分钟，不满足本次模拟要求':
   rides.some(r=>r.available<t.riders.length)?'所选车次模拟余票不足':
   legs.some((l,i)=>i&&Date.parse(l.date)+l.rides[0].start*60000<Date.parse(legs[i-1].date)+legs[i-1].rides.at(-1)!.end*60000)?'下一段出发早于上一段抵达':''
 const savedMinutes=rides.reduce((s,r)=>s+r.options[1].minutes-r.minutes,0)
 const reasons=[legs.some(l=>l.gap!==null)?'南京南同站换乘，预留 '+legs[0].gap+' 分钟。':'各行程段均为直达，中途无需换乘。',
   left===null?'人均铁路费用 ¥'+total/t.riders.length+'。':left>=0?'在预算内，剩余 ¥'+left+'。':'超出预算 ¥'+(-left)+'。',
   '首段 '+clock(legs[0].rides.at(-1)!.end)+' 抵达'+legs[0].city+'。']
 if(savedMinutes>0)reasons.push('相较各段经济车次，列车运行合计少 '+savedMinutes+' 分钟。')
 return {legs,budget,total,left,invalid,reasons}
}
export function alternatives(t:Trip){
 return preferences.map((label,i)=>{
   const plan={...t,preference:i,choices:t.choices.map(()=>i)}
   return {label,plan,...quote(plan)}
 }).filter(o=>!o.invalid)
}
export function summary(t:Trip){
 const result=quote(t)
 const lines=result.legs.map(l=>dateLabel(l.date)+'　'+l.rides.map(r=>r.code+' '+r.stations[0]+' '+clock(r.start)+' → '+r.stations.at(-1)+' '+clock(r.end)+(r.end>=1440?'（次日）':'')).join('，同站换乘 '))
 return [t.name+' · '+t.riders.join('、')+' · '+seats[t.seat],...lines,'模拟合计 ¥'+result.total].join('\n')
}
export function description(t:Trip){
 const q=quote(t)
 const floor=Math.min(...alternatives(t).map(o=>o.total))
 return '已为 **'+t.riders.length+' 人** 整理'+q.legs.length+' 段行程，'+seats[t.seat]+'合计 **¥'+q.total+'**。\n\n'+
 (q.left!==null&&q.left<0&&floor>q.budget!?'当前没有预算内的可行方案。最便宜的组合也需要 **¥'+floor+'**，要调整预算吗？':q.reasons.slice(0,2).join(''))+
 '\n\n'+(t.scene===3?'可以展开南京南的换乘信息，或告诉我想换哪一班。':t.scene===6?'这班车次日抵达。可以展开经停站，也可以换一班车。':'可以直接告诉我“改成三个人，预算 2000 元”，或在右侧调整。')
}
export function prompt(t:Trip){
 return ['一个人从成都去重庆，选一趟上午出发的高铁。','两个人周末从武汉去上海，周六去周日回，往返预算 1500 元。','两个人从武汉出发，依次游南京、杭州、上海，第五天回武汉。','武汉去上海，两个人，想在南京南同站换乘，至少留 30 分钟。','武汉往返上海，两个人，先按 1800 元安排，日期可能会改。','两个人武汉往返上海，总预算只有 900 元，够吗？','北京到西安，两个人，看看晚上出发的车次和经停站。'][t.scene]
}
