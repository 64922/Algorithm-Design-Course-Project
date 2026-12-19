import {routeTrip,sample,description,type Trip} from '../planner/model'
import {planReply} from '../planner/conversation'
import {routes,matchRoute,type Route} from './routes'
import {answer,type Turn} from './demo'

export type Context={trip?:Trip,route?:Route,id:number,num:number,mode:number}
export type Branch={turns:Turn[],context:Context}
export const empty:Context={id:0,num:2,mode:0}
export const scenes=[
 ['周末去哪儿','发送已填好的回答，再试着说“改成三个人”或“第二个方案”。'],
 ['周末往返查询','展开蓝色进度行查看各站。完成后可重播。'],
 ['学生票与优惠区间','悬停或点击正文中的编号，关闭来源后检查原行程。'],
 ['周末出行清单','点击输入框右下角停止，再点击回答下方的重新生成。'],
 ['同行人数调整','用回答下方的箭头切换版本，或悬停自己的消息进行编辑。'],
 ['查询连接超时','先在输入框写下草稿，再点击重新尝试。']
]
export const review=/\/Chat-[1-6]\.html$/.test(location.pathname)
export const initialScene=review?Number(location.pathname.slice(-6,-5)):0
export const failures=[
 ['车次查询超时','暂时无法获取最新车次。已保留出发地、目的地和人数。'],
 ['模型响应失败','本轮回复未能完成。上一次的结果仍可查看。'],
 ['网络连接中断','连接中断，未提交任何订单。请恢复连接后重试。'],
 ['未找到合适车次','没有符合本轮时间限制的车次。可以取消该限制后重新查询。'],
 ['缺少可靠依据','当前资料不足，无法核实这项规则。请补充问题或重新检索。'],
 ['听写失败','没有识别到有效语音。文字草稿已保留，可继续输入或重试听写。']
]
export const checklist='帮我列一份去上海过周末的详细出行清单。'
const longText=`### 出发前一天

- **核对车站。** 看清车票上的出发站和到达站，把酒店地址、返程时间一起存进手机。
- **收好随身物品。** 证件、手机、充电线放在随手能拿到的位置。两天一夜尽量只带一个背包。
- **确认天气。** 江边傍晚可能有风，带件轻薄外套。

### 周六 · 到上海后

先去住处寄存行李。下午沿苏州河散步，经过外白渡桥，傍晚到外滩看浦东的灯光。把晚饭安排在步行范围内，第一天不用反复换乘。

| 时段 | 安排 | 备选 |
| --- | --- | --- |
| 午后 | 苏州河步道 | 咖啡馆 |
| 傍晚 | 外滩看日落 | 室内观景 |
| 晚上 | 附近晚餐 | 提前回酒店 |

---

### 周日 · 留足返程时间

上午选一处离住处近的街区。退房后先确认行李寄存点的位置，再决定午餐地点。出发去车站前，核对一次实际路况、进站口和检票时间。

> 如果你告诉我住在哪个街区，我可以把两天的步行顺序排得更紧凑。`

export function respond(q:string,before:Context,previous:Turn[],pick?:number,people?:number,alternate=false):Branch{
 const policy=/学生|核验|优惠区间|毕业/.test(q)
 const direct=matchRoute(q)
 if(!review&&!policy){
   const special=/武汉.*南京.*杭州.*上海/.test(q)?2:/武汉.*上海/.test(q)&&/南京.*换乘/.test(q)?3:/北京.*西安/.test(q)&&/晚上|夜行/.test(q)?6:-1
   if(special>=0&&!before.trip){
     const trip=sample(special)
     return {context:{trip,id:0,num:trip.riders.length,mode:1},turns:[...previous,{q,a:description(trip),before,steps:['整理行程段','验证时间与费用']}]}
   }
   if(before.trip&&(!direct||direct===before.trip.route)&&!/清单|行李/.test(q))return planReply(q,before,previous)
 }
 const prior=previous.slice(-2).map(t=>t.q+' '+t.a).join(' ')
 const matched=direct??(!before.route&&!/清单|行李/.test(previous.at(-1)?.q??'')?matchRoute(prior+' '+q):undefined)
 const route=matched??before.route
 const num=people??Number(q.match(/([1-5])\s*个?人/)?.[1]||(/三个人|三人/.test(q)?3:/两个人|两人/.test(q)?2:/一个人|一人/.test(q)?1:before.num))
 const id=pick??(/最快|第三|晚一点/.test(q)?2:/便宜|第二|经济/.test(q)?1:/第一|综合/.test(q)?0:matched?0:before.id)
 let msg=answer(q,num,route??routes[0],!!route)
 if(/清单|行李/.test(q))msg={q,a:longText,steps:[],slow:true}
 else if(/你好|您好/.test(q)&&!matched)msg={q,a:'你好！我是 RailMind。你可以告诉我出发地、目的地和同行人数，也可以问我铁路出行问题。',steps:[]}
 else if(!route&&!msg.citation&&!/退票|改签|订票|买票|预订/.test(q)){
   const from=routes.find(r=>q.includes(r.from))
   msg.a=from?'从 **'+from.from+'** 出发，想去哪个城市？比如可以去 **'+from.to+'** 度过周末。':'你打算从哪里出发，去哪个城市？告诉我同行人数，我可以一起算往返费用。'
 }
 const plan=route&&msg.steps.length&&!msg.citation
 const context:Context=plan?{route,id,num,mode:/比较|三套|对比/.test(q)?2:1}:{...before,num:before.route?before.num:num}
 if(plan&&route){
   if(!review){
     const single=/单程|只去/.test(q)
     const trip=routeTrip(route,num,id,single)
     const limit=q.match(/预算[^0-9]{0,6}(\d+)/)
     if(limit)trip.budget=Number(limit[1])
     if(/一等座/.test(q))trip.seat=1
     context.trip=trip
     if(single||limit||trip.seat){
       msg.steps=['理解出行需求','查询模拟车次','整理行程方案']
       msg.a=description(trip)
       msg.before=before
       return {context,turns:[...previous,msg]}
     }
   }
   msg.planning=true
   const o=route.options[id]
   msg.steps=['理解出行需求','查询'+route.from+'至'+route.to+'的去程','核对周日返程与总价','整理行程方案']
   if(context.mode===2){
     msg.a+='\n\n| 方案 | 出发 | 往返合计 |\n| --- | --- | --- |\n'+route.options.map(v=>'| '+v.name+' | '+v.depart+' | ¥'+v.price*num*2+' |').join('\n')
   }else{
     msg.a='**'+route.from+' → '+route.to+'**，建议选「'+o.name+'」。'+num+' 人往返共 **¥'+o.price*num*2+'**。\n\n'+
       '- **周六去程**　'+o.train+'，'+o.depart+' 从'+route.stations[0]+'出发，'+o.arrive+' 到'+route.stations.at(-1)+'。\n'+
       '- **周日返程**　'+route.back.train+'，16:10 出发，'+route.back.arrive+' 抵达'+route.stations[0]+'。\n\n'+
       (o.price*num*2>1500?'超过示例预算，可以试试经济方案。':'你可以继续说“比较三套方案”，或直接调整人数。')
   }
 }
 if(alternate&&msg.a)msg.a=plan&&route?'按 **'+num+' 人** 计算，每人往返 **¥'+route.options[id].price*2+'**。\n\n'+msg.a:
    msg.slow?'这次按出发时间来整理。\n\n'+msg.a:msg.citation?'先核对乘车区间，再核对资质。\n\n'+msg.a:'换个问法，'+msg.a
 msg.before=before
 return {turns:[...previous,msg],context}
}

// 同一位置只存放未显示的分支。切换前连同后续追问与画布状态一起归档。
export function branch(current:Branch,index:number,target?:number,replacement?:Branch):Branch{
 const pivot=current.turns[index]
 const {versions,position,...plain}=pivot
 const slots=versions?.slice()??[]
 slots[position??0]={turns:[plain,...current.turns.slice(index+1)],context:current.context}
 const next=target??slots.length
 const chosen=replacement??slots[next]!
 slots[next]=undefined
 const [first,...tail]=chosen.turns
 return {context:chosen.context,turns:[...current.turns.slice(0,index),{...first,versions:slots,position:next},...tail]}
}

export function scenario(n:number,failure=0):Branch{
 const first=respond(routes[0].prompt,empty,[])
 switch(n){
 case 1:return {context:empty,turns:[
   {q:'这周末想换个城市走走，只有两天时间。',a:'两天一夜可以把行程排得轻松些。**你从哪里出发，几个人一起去？**',steps:[]},
   {q:'武汉出发，我们两个人，想看夜景。',a:'可以考虑 **上海**。周六中午到，傍晚在外滩看浦东夜景，周日下午返程。\n\n要不要帮你比较一下两个人的往返车次？',steps:[]}
 ]}
 case 2:return first
 case 3:return respond('这趟能用学生票吗？怎么核验？',first.context,first.turns)
 case 4:return respond(checklist,empty,[])
 case 5:return branch(first,0,undefined,respond(routes[0].prompt.replace('两个人','三个人'),empty,[]))
 case 6:{
   const q=failure===4?'学生优惠票怎么核验？':failure===5?'帮我听写下一段行程。':routes[2].prompt
   const steps=[['读取出行需求','查询车次'],['整理上下文','请求模型'],['提交问题','接收回答'],['查询车次','筛选时刻'],['检索资料','核对依据'],['结束录音','识别语音']]
   return {context:empty,turns:[{q,a:'',steps:steps[failure],failure,before:empty}]}
 }
 default:return {context:empty,turns:[]}
 }
}
