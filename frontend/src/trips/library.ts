import {useState} from 'react'
import {day,origin,routeTrip,sample,quote,type Trip} from '../planner/model'
import {routes} from '../services/routes'
export const entry=location.pathname.match(/Trips-([ABC])\.html$/)?.[1]
export const scenes=['全部行程','即将出发','多城市详情','搜索与筛选','管理行程','AI 续编','空行程','旅行足迹']
export const today='2027-06-16'
export const filters=['全部','规划中','待出发','已结束']
export const pathOf=(t:Trip)=>[origin(t),...quote(t).legs.map(l=>l.city)]
export const days=(t:Trip)=>(Date.parse(t.dates[0])-Date.parse(today))/86400000
export type RecordTrip={id:number,t:Trip,order?:string,edited:number}
function seed(id:number,t:Trip,name:string,offset:number,ordered=true):RecordTrip{
 const delta=offset-days(t)
 return {id,t:{...t,name,dates:t.dates.map(d=>day(d,delta))},order:ordered?'RM-06'+String(id).padStart(3,'0'):undefined,edited:100-id}
}
const presets=[
 seed(1,sample(1),'上海周末行',3),
 seed(2,sample(2),'江南三城漫游',18,false),
 seed(3,routeTrip(routes[1],2,0),'长安寻古之旅',27),
 seed(4,routeTrip(routes[2],1,0),'成渝山城之旅',-9),
 seed(5,routeTrip(routes[3],2,0),'湾区双城记',-22),
 seed(6,routeTrip(routes[4],2,0),'西湖春日散步',-47),
 seed(7,routeTrip(routes[5],2,0),'长沙美食之旅',-63),
 seed(8,sample(1),'上海博物馆之旅',-80),
 seed(9,routeTrip(routes[1],1,0),'西安城墙骑行',-124)
]
export const orders=presets.filter(p=>p.order)
export const archive=orders.filter(p=>days(p.t)<0)
export const status=(p:RecordTrip)=>!p.order?1:p.t.dates.at(-1)!<today?3:2
type Edit={kind:string,p?:RecordTrip,draft?:Trip}
export function useLibrary(){
 const [style,setStyle]=useState(entry??'C'),[scene,setScene]=useState(0)
 const [items,update]=useState(presets),[detail,show]=useState(0),[map,atlas]=useState(false)
 const [query,search]=useState(''),[filter,select]=useState(0),[sort,orderBy]=useState(0)
 const [chosen,choose]=useState<number[]>([]),[compare,inspect]=useState(false)
 const [edit,ask]=useState<Edit>(),[source,bind]=useState<{session:number,id:number}>()
 function reset(i:number){
   setScene(i);update(i===6?[]:presets);show(i===2?2:0);atlas(i===7);inspect(false);choose([])
   search(i===3?'上海':'');select(i===1?2:0);orderBy(0);bind(undefined)
   ask(i===4?{kind:'管理行程',p:presets[0]}:undefined)
   return presets[1]
 }
 function commit(p:RecordTrip|undefined,t:Trip,rename=false){
   const now=Date.now(),id=p?.id??now
   const next={id,t,edited:now,order:p&&(rename||p.t===t)?p.order:undefined}
   update(old=>[next,...old.filter(x=>x.id!==id)])
   ask(undefined);return id
 }
 function remove(p:RecordTrip){
   update(items.filter(x=>x.id!==p.id));choose(chosen.filter(id=>id!==p.id))
   show(0);ask(undefined)
 }
 function list(){show(0);inspect(false);atlas(false)}
 function clear(){select(0);search('');orderBy(0)}
 return {style,setStyle,scene,items,detail,show,map,atlas,query,search,filter,select,sort,orderBy,chosen,choose,compare,inspect,edit,ask,source,bind,reset,commit,remove,list,clear}
}
export type Library=ReturnType<typeof useLibrary>
