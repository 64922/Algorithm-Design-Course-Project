import React,{useEffect,useRef,useState} from 'react'
import {createRoot} from 'react-dom/client'
import * as Dialog from '@radix-ui/react-dialog'
import {ArrowUp,ArrowUpRight,ArrowLeftRight,PanelLeft,SquarePen,Search,MapPinned,Tickets,BookOpen,FlaskConical,MessagesSquare,Mic,Square,Check,Bookmark,X,Minus,Plus,TrainFront,Info,CalendarDays,RotateCcw,ChevronRight,PanelRight,ChevronLeft} from 'lucide-react'
import {Chat,Reader} from './Chat'
import {branch,empty,failures,initialScene,respond,review,scenario,scenes,type Branch} from './services/dialogue'
import {Orders,useTickets} from './studio/Orders'
import {Knowledge} from './studio/Knowledge'
import {Lab} from './studio/Lab'
import './studio/studio.css'
import {Trips,TripReview,LibraryDialog} from './trips/Trips'
import {entry,useLibrary,type RecordTrip} from './trips/library'
import {Compare,Review} from './compare/Compare'
import {useCompare} from './compare/useCompare'
import {layout,explain} from './compare/rank'
import {Planner} from './planner/Planner'
import {names,sample,type Trip} from './planner/model'
import {confirmation,openPlan,planScene} from './planner/conversation'
import {Mark} from './Art'
import type {Turn} from './services/demo'
import {CityGallery,CityPhoto} from './Cities'
import './style.css'

import {routes,type Route} from './services/routes'
import {History,seeds,type Entry,type HistoryStatus} from './History'
import {Voice} from './Voice'
import {Inspiration} from './Inspiration'
import {ApiError,conversationGroup,createConversation,deleteConversation,getConversation,getConversationMessages,isFormalRuntime,listConversations,newClientMessageId,postConversationMessage,renameConversation,type Conversation} from './services/conversations'

const formal=isFormalRuntime()
const studio=Number(location.pathname.match(/Studio-([234])[.]html$/)?.[1]??0)
const nav=['智能出行','我的行程','订单中心','铁路知识','算法实验室']
const icons=[MessagesSquare,MapPinned,Tickets,BookOpen,FlaskConical]

function App(){
 const [mini,M]=useState(false), [page,P]=useState(0)
 const [turns,T]=useState<Turn[]>([]),[input,I]=useState(''),[mode,H]=useState(0)
 const [id,S]=useState(0),[num,N]=useState(2)
 const [dialog,D]=useState(''),[search,Q]=useState(''),[count,C]=useState(-1)
 const [trip,setTrip]=useState<Trip>()
 const tickets=useTickets()
 const [orders,addOrders]=useState<Trip[]>([])
 const pendingOrder=useRef<Trip|undefined>(undefined)
 const compare=useCompare()
 const library=useLibrary()
 function resume(p:RecordTrip){
   library.bind({session:sequence.current+1,id:p.id})
   library.list();launchPlan(p.t,true)
 }
 function launchLibrary(i:number){
   const p=library.reset(i)
   fresh();P(1);M(false);F('');D('')
   if(i===5)resume(p)
 }
 function storeTrip(t:Trip){
     const p=library.source?.session===active?library.items.find(item=>item.id===library.source?.id):undefined
     if(p&&p.t!==t){library.ask({kind:'保存行程',p,draft:t});return}
     if(!p){
       const id=library.commit(undefined,t)
       library.bind({session:active,id});library.list();library.clear()
     }
   F('已保存到我的行程，本次打开有效')
 }
 function launchPlan(t:Trip,reopen=false){
   remember()
   const key=++sequence.current
   const b=openPlan(t,reopen)
   setActive(key);Y(old=>[{key,title:t.name,q:b.turns[0].q,group:'今天'},...old])
   P(0);M(false);D('');F('');I('');show(b)
 }
 function launchCompare(i:number,j:number){
   const {t,q,a}=compare.reset(i,j,sequence.current+1)
   launchPlan(t);H(2);T([{q,a,steps:['核验模拟车次','计算可行组合','比较价格和耗时']}])
 }
 function adopt(t:Trip){
   updateTrip(t);H(1);compare.expand(false);F('已采用方案，行程已更新')
 }
 function updateTrip(t:Trip){
   compare.clearSelection()
   pendingOrder.current=undefined;setTrip(t);N(t.riders.length)
   Y(old=>old.map(e=>e.key===active?{...e,title:t.name}:e))
 }
 const [width,W]=useState(review?51:54),[toast,F]=useState('')
 const field=useRef<HTMLTextAreaElement>(null)
 const [scene,setScene]=useState(initialScene)
 const [failure,setFailure]=useState(0)
 const [reading,readSource]=useState(0)
 const [step,setStep]=useState(0)
 const [slowTasks,slow]=useState(false)
 const start=useRef(0)
 const snapshot=():Branch=>({turns,context:{trip,route:current,id,num,mode}})
 function begin(long=false){
   start.current=performance.now();slow(long);setStep(0);C(0)
 }
 function show(b:Branch){
   pendingOrder.current=undefined
   const {route,id,num,mode}=b.context
   T(b.turns);setTrip(b.context.trip);setCurrent(route);S(id);N(num);H(mode);readSource(0);setVoice(false);C(-1)
 }
 function launch(n:number,reason=0){
   const b=scenario(n,reason)
   const key=++sequence.current
   setScene(n);setFailure(reason);setActive(key)
   Y([...seeds,{key,title:scenes[n-1][0],q:b.turns[0].q,group:'今天'}])
   P(0);M(false);D('');F('');show(b)
   I(n===1?'好，帮我比较武汉到上海的三套方案。':n===6&&reason===5?'周末去重庆':'')
   if(n===2||n===4)begin(n===2)
 }
 useEffect(()=>{if(studio)P(studio);if(entry)launchLibrary(0);if(layout)launchCompare(0,0);if(initialScene)launch(initialScene);if(planScene)launchPlan(sample(planScene-1));if(formal)void loadHistory()},[])
 function revise(index:number,q:string,action:'edit'|'retry'|'regenerate'){
   if(running)return
   const old=turns[index]
   if(old.failure===5&&action==='retry'){setVoice(true);return}
   const before=action==='edit'?(old.before??empty):index===turns.length-1?snapshot().context:old.before??empty
   const prefix=turns.slice(0,index)
   const result=respond(q,before,prefix,undefined,undefined,action==='regenerate'&&(old.position??0)%2===0)
   const replacement={turns:result.turns.slice(index),context:result.context}
   if(action==='retry'&&index===turns.length-1)show(result)
   else show(branch(snapshot(),index,undefined,replacement))
   begin()
 }
 function interrupted(){
   return turns.map(t=>t===last?{...t,stopped:true,a:t.a.slice(0,count),finished:Math.min(step,t.steps.length)}:t)
 }
 const running=count>=0,compact=mini||!!mode||!!reading, home=!page&&!turns.length
 type Plan={route:Route,id:number,num:number}
 const [saved,B]=useState<Plan[]>([{route:routes[0],id:0,num:2}])
 const [current,setCurrent]=useState<Route>()
 const [voice,setVoice]=useState(false)
 const [active,setActive]=useState(0)
 useEffect(()=>{
   if(!layout){compare.clearSelection();compare.expand(false);compare.scores(false);compare.details(true)}
 },[active])
 const [editing,setEditing]=useState<Entry>()
 const [hist,Y]=useState<Entry[]>(formal?[]:seeds)
 const [histStatus,setHistStatus]=useState<HistoryStatus|undefined>(formal?{text:'正在加载会话…'}:undefined)
 const [searchHits,setSearchHits]=useState<Conversation[]|null>(null)
 const sequence=useRef(0)
 const serverKeys=useRef(new Map<string,number>())
 const entryServers=useRef(new Map<number,string>())
 const historyChain=useRef(new Map<number,Promise<void>>())
 const historyToken=useRef(0)
 const searchToken=useRef(0)
 const openToken=useRef(0)
 const errorText=(error:unknown)=>error instanceof Error&&error.message?error.message:'操作失败，请稍后重试'
 function keyForServer(id:string){
   const existing=serverKeys.current.get(id)
   if(existing!==undefined)return existing
   const key=++sequence.current
   serverKeys.current.set(id,key)
   return key
 }
 function serverEntry(conversation:Conversation):Entry{
   const key=keyForServer(conversation.id)
   entryServers.current.set(key,conversation.id)
   return {key,title:conversation.title??'新对话',group:conversationGroup(conversation.updatedAt),q:'',serverId:conversation.id,updatedAt:conversation.updatedAt}
 }
 function sortEntries(entries:Entry[]){
   return formal?[...entries].sort((a,b)=>(b.updatedAt??'').localeCompare(a.updatedAt??'')):entries
 }
 function applyServerConversation(key:number,conversation:Conversation){
   serverKeys.current.set(conversation.id,key)
   entryServers.current.set(key,conversation.id)
   Y(old=>sortEntries(old.map(e=>e.key===key?{...e,serverId:conversation.id,title:conversation.title??'新对话',group:conversationGroup(conversation.updatedAt),updatedAt:conversation.updatedAt}:e)))
 }
 function removeEntry(key:number){
   const serverId=entryServers.current.get(key)
   entryServers.current.delete(key)
   if(serverId&&serverKeys.current.get(serverId)===key)serverKeys.current.delete(serverId)
   Y(old=>old.filter(e=>e.key!==key))
 }
 async function loadHistory(){
   if(!formal)return
   const token=++historyToken.current
   setHistStatus({text:'正在加载会话…'})
   try{
     const items=await listConversations()
     if(token!==historyToken.current)return
     const entries=items.map(serverEntry)
     Y(sortEntries(entries))
     setHistStatus(entries.length?undefined:{text:'还没有会话，发送第一条消息开始记录。'})
   }catch(error){
     if(token!==historyToken.current)return
     setHistStatus({text:`加载会话失败：${errorText(error)}`,retry:()=>{void loadHistory()}})
   }
 }
 function enqueueHistory(key:number,task:()=>Promise<void>){
   const previous=historyChain.current.get(key)??Promise.resolve()
   const next=previous.then(task,task)
   historyChain.current.set(key,next)
   void next.finally(()=>{if(historyChain.current.get(key)===next)historyChain.current.delete(key)})
 }
 function persistMessage(key:number,content:string){
   enqueueHistory(key,async()=>{
     try{
       let serverId=entryServers.current.get(key)
       if(!serverId){
         const created=await createConversation()
         serverId=created.id
         applyServerConversation(key,created)
       }
       await postConversationMessage(serverId,{clientMessageId:newClientMessageId(),content,source:'text'})
       const conversation=await getConversation(serverId)
       applyServerConversation(key,conversation)
     }catch(error){
       F(`消息保存失败：${errorText(error)}`)
     }
   })
 }
 async function runSearch(value:string){
   if(!formal)return
   const token=++searchToken.current
   setSearchHits(null)
   try{
     const items=await listConversations(value.trim())
     if(token!==searchToken.current)return
     setSearchHits(items)
   }catch(error){
     if(token!==searchToken.current)return
     setSearchHits([])
     F(`搜索会话失败：${errorText(error)}`)
   }
 }
 async function openServerConversation(entry:Entry){
   const serverId=entry.serverId??entryServers.current.get(entry.key)
   if(!serverId){F('会话不存在或已被删除');return}
   const token=++openToken.current
   remember()
   try{
     const messages=await getConversationMessages(serverId)
     if(token!==openToken.current)return
     let context=empty,restored:Turn[]=[]
     for(const message of messages){
       if(message.role==='user'){
         const b=respond(message.content,context,restored)
         context=b.context;restored=b.turns
       }
     }
     setActive(entry.key)
     show({turns:restored,context})
     P(0);D('');Q('');I('');C(-1)
     Y(old=>old.some(e=>e.key===entry.key)?old:sortEntries([entry,...old]))
   }catch(error){
     if(token!==openToken.current)return
     F(`打开会话失败：${errorText(error)}`)
     if(error instanceof ApiError&&error.status===404)await loadHistory()
   }
 }
 async function confirmEdit(){
   if(!editing)return
   const name=search.trim()
   if(dialog==='删除'){
     const serverId=formal?editing.serverId??entryServers.current.get(editing.key):undefined
     if(serverId){
       try{
         await deleteConversation(serverId)
         if(active===editing.key)fresh()
         removeEntry(editing.key)
         D('')
       }catch(error){
         F(`删除会话失败：${errorText(error)}`)
         if(error instanceof ApiError&&error.status===404){
           if(active===editing.key)fresh()
           removeEntry(editing.key)
           D('')
           await loadHistory()
         }
       }
     }else{
       if(active===editing.key)fresh()
       Y(old=>old.filter(x=>x.key!==editing.key))
       D('')
     }
     return
   }
   if(!name)return
   const serverId=formal?editing.serverId??entryServers.current.get(editing.key):undefined
   if(serverId){
     try{
       const updated=await renameConversation(serverId,name)
       applyServerConversation(editing.key,updated)
       D('')
     }catch(error){
       F(`重命名失败：${errorText(error)}`)
       if(error instanceof ApiError&&error.status===404){D('');await loadHistory()}
     }
   }else{
     Y(old=>old.map(x=>x.key===editing.key?{...x,title:name}:x))
     D('')
   }
 }
 const route=current??routes[0],{from,to,stations,options,back}=route
 const first=stations[0],final=stations.at(-1)!
 const isSaved=saved.some(p=>p.route===route&&p.id===id&&p.num===num)
 const title=hist.find(e=>e.key===active)?.title
 const suggestions=['帮我规划一次周末旅行','两个人出行，怎么坐更划算？','学生票有什么优惠？']
 function remember(){
   if(!active)return
   const snapshot=running?interrupted():turns
   const state=querying?last?.before??empty:{trip,route:current,id,num,mode}
   Y(old=>old.map(e=>e.key===active?{...e,turns:snapshot,draft:input,...state}:e))
 }
 function fresh(){
   pendingOrder.current=undefined;remember();setScene(0);readSource(0);setTrip(undefined);setCurrent(undefined);setActive(0);setVoice(false)
   T([]);I('');N(2);S(0);M(false);H(0);P(0);C(-1);D('');F('')
 }
 function openEntry(e:Entry){
   pendingOrder.current=undefined;readSource(0);setScene(0)
   if(e.key===active){P(0);if(current||trip)H(1);D('');return}
   if(formal&&!e.turns){void openServerConversation(e);return}
   if(!e.turns){send(e.q,true,undefined,undefined,e.key);return}
   remember();setActive(e.key);setTrip(e.trip);setCurrent(e.route);setVoice(false)
   T(e.turns);S(e.id??0);N(e.num??2);H(e.mode??0);P(0);D('');C(-1);I(e.draft??'')
 }
 function send(raw:string,reset=false,pick?:number,people?:number,key?:number){
   const q=raw.trim();if(!q)return
   if(trip&&!reset&&/比较|对比/.test(q)&&!/[一二三四1234]套|组合|预算|改成/.test(q)){
     const {a}=explain(trip,compare.view(trip,active).r)
     T([...turns,{q,a,steps:['核对当前行程','重新比较'],before:snapshot().context}])
     H(2);begin();I('');return
   }
   if(trip&&!reset&&mode===2){
     const result=compare.view(trip,active).interpret(q)
     if(result){
       T([...turns,{q,a:result.a,steps:['核对当前方案','整理结果'],before:snapshot().context}])
       if(result.plan)adopt(result.plan)
       begin();I('');return
     }
   }
   const b=respond(q,reset?empty:snapshot().context,reset?[]:turns,pick,people)
   if(reset){remember();setScene(0)}
   if(reset||!active){
     const next=key??++sequence.current
     setActive(next)
     const r=b.context.route
     if(formal){
       const entryKey=key??next
       if(!key)Y(old=>[{key:next,title:'新对话',group:'今天',q,updatedAt:new Date().toISOString()},...old])
       persistMessage(entryKey,q)
     }else if(!key)Y(old=>[{key:next,title:r?r.from+'至'+r.to+'周末旅行':q,group:'今天',q},...old])
   }else if(formal){
     persistMessage(active,q)
   }
   // 只有当前输入框直接提交的确认可以生成订单，历史分支和重新生成只恢复视图。
   const reply=b.turns.at(-1)!
   if(b.context.mode===2&&b.context.trip&&(!trip||reset||/比较|对比/.test(q))){
     const plan=b.context.trip
     reply.a=explain(plan,compare.view(plan,reset?-2:active).r).a
   }
   if(!reset&&trip&&pendingOrder.current===trip&&confirmation.test(q)){
     addOrders(old=>[trip,...old])
     reply.a='已生成本地模拟订单 **RM-P'+(orders.length+1)+'**。请在订单中心查看。没有向铁路系统提交订单或扣款。'
   }
   if(b.context.mode!==2)compare.clearSelection()
   show(b)
   if(b.context.trip?.confirmed&&b.context.trip!==trip)pendingOrder.current=b.context.trip
   begin();I('');P(0);D('');Q('')
 }
 function fill(value:string){
   I(value)
   requestAnimationFrame(()=>field.current?.focus())
 }
 const links=(filter:string)=>hist.filter(x=>x.title.includes(filter)).map(e=>
   <button key={e.key} className="history" onClick={()=>openEntry(e)}>{e.title}</button>)
 const last=turns.at(-1),item=options[id],total=num*item.price*2
 useEffect(()=>{if(!toast)return;const t=setTimeout(()=>F(''),2200);return()=>clearTimeout(t)},[toast])
 useEffect(()=>{
  if(!running||!last)return
  const task=step<last.steps.length
  const t=setTimeout(()=>{
    if(task){setStep(step+1);return}
    if(count>=last.a.length){
      C(-1)
      const elapsed=(performance.now()-start.current)/1000
      T(old=>old.map(t=>t===last?{...t,elapsed}:t))
    }else C(count+(last.slow?2:4))
  },task?(slowTasks?1250:240):last.slow?66:25)
  return ()=>clearTimeout(t)
 },[count,last,step,slowTasks])
 const querying=running&&last?.planning&&step<last.steps.length
 function stop(){
   if(!running)return
   const context=querying?last.before??empty:snapshot().context
   show({turns:interrupted(),context})
 }
 const composer=<div className="composer">
  {voice?<Voice finish={accept=>{setVoice(false);if(accept){if(last?.failure===5){T(turns.map(t=>t===last?{...t,steps:[],failure:undefined,a:'示例转写已填入输入框，请检查后发送。'}:t));fill(input+'，两个人从成都出发。')}else fill(input+route.prompt)}}}/>:<><textarea aria-label="出行需求" ref={field} rows={2} placeholder="描述你的出行计划，或问我铁路出行问题…" value={input} onChange={e=>I(e.target.value)}
  onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();if(!running)send(input)}}}/>
  <div className="flex items-center justify-end gap-2">
   <button title="语音听写演示" aria-label="语音听写演示" disabled={running} onClick={()=>setVoice(true)}><Mic/></button>
   <button className="send" aria-label={running?'停止生成':'发送消息'} disabled={!running&&!input.trim()} onClick={()=>running?stop():send(input)}>{running?<Square size={15} fill="white"/>:<ArrowUp/>}</button>
  </div></>}</div>
 const intro=<div className="intro B">
 <div className="introText">
 <small><span className="miniLine"/> RAILMIND　/　出行工作台</small>
 <h1>你的下一站，<br/>在哪里<span>？</span></h1>
 <p>从一句话开始，规划一趟铁路旅行。</p>
 {composer}
 <div className="suggestions">{suggestions.map((q,i)=>{
   const Icon=[MapPinned,Tickets,BookOpen][i]
   return <button key={q} onClick={()=>fill(q)}><Icon/>{q}<ArrowUpRight/></button>
 })}</div>
 </div>
 <Inspiration editing={!!input||voice||!!dialog} onPlan={q=>send(q,true)}/>
 </div>
 // 已验收的对话演示文件保留原画布快照。正式入口只在等待查询期间使用进度占位。
 const panel=<aside className="canvas" style={{width:width+'%'}}>
 <div className="grip" onPointerDown={e=>e.currentTarget.setPointerCapture(e.pointerId)} onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))W(Math.max(42,Math.min(61,(innerWidth-e.clientX)/(innerWidth-72)*100)))}}/>
 <div className="inside"><div className="flex items-center justify-between"><b>{mode===2?'方案对比':'行程画布'}</b><button aria-label="关闭画布" onClick={()=>H(0)}><X/></button></div>
 <div className="flex items-center justify-between"><h2>{from} <ArrowLeftRight/> {to}</h2><CityPhoto city={to} compact/></div>
 <div className="stops">{stations.map(x=><span key={x}>{x}</span>)}</div>
 {querying?<div className="preparing" aria-live="polite">
  <div><CalendarDays/> 周六 – 周日　·　{num} 人</div>
  {['周六去程','周日返程'].map((name,i)=><section key={i}>
    <b>{name}</b>
    {step>i+1?<p>{i?back.train:item.train}　{i?'16:10':item.depart} — {i?back.arrive:item.arrive}</p>:
    <p>{step===i+1?'正在查询…':'等待查询'}</p>}
  </section>)}
  <p>往返车次确认后显示参考总价</p>
 </div>:<>
 <div className="flex items-center gap-2"><CalendarDays/>周六 – 周日 <span className="grow"/><button aria-label="减少人数" disabled={num===1} onClick={()=>N(num-1)}><Minus/></button>{num} 人<button aria-label="增加人数" disabled={num===5} onClick={()=>N(num+1)}><Plus/></button></div>
 <div className="tabs">{['行程详情','方案对比'].map((t,i)=><button key={t} className={mode===i+1?'active':''} onClick={()=>H(i+1)}>{t}</button>)}</div>
 {mode===2?options.map((o,i)=><button key={i} className={'option '+(i===id?'picked':'')} onClick={()=>{S(i);H(1)}}><strong>{o.name} {i===id&&<Check/>}<span>¥{o.price*num*2}</span></strong><p>去程 {o.depart} — {o.arrive}　·　{o.duration}</p><p>返程 16:10 — {back.arrive}　·　二等座</p></button>):
 [0,1].map(i=><article key={i} className="ticket"><label>{i?'返程　周日　':'去程　周六　'}<b className="trainCode">{i?back.train:item.train}</b><span>二等座 × {num}</span></label><div className="rail"><div>{i?'16:10':item.depart}<p>{i?final:first}</p></div><div className="track">{i?back.duration:item.duration}<hr/>途经{route.via}</div><div>{i?back.arrive:item.arrive}<p>{i?first:final}</p></div></div></article>)}
 <div className="total">全程参考总价 <strong key={total}>¥{total}</strong></div>
 <p className={total>1500?"warning":""}>{total>1500?'超出示例预算 ¥'+(total-1500):'示例预算 ¥1,500　·　剩余 ¥'+(1500-total)}</p>
 <button className={isSaved?"primary saved":"primary"} onClick={()=>{if(!isSaved)B([{route,id,num},...saved]);F('已保存至「我的行程」，本次打开有效')}}>{isSaved?<><Check/>已保存</>:<><Bookmark/>保存计划</>}</button>
 {(id!==0||num!==2)&&<button disabled={running} className="sync" onClick={()=>send('按当前方案和'+num+'人重新计算',false,id,num)}>在对话中更新报价 <ArrowUpRight/></button>}
 </>}
 </div></aside>
 const records=review&&page===1&&<><h3>已保存的行程</h3>

 {saved.map(p=><button key={[p.route.from,p.id,p.num].join('-')} className="line" onClick={()=>send(p.route.prompt.replace('两个人',p.num+'人'),true,p.id,p.num)}>
 <TrainFront/>{p.route.from} ⇄ {p.route.to}　{p.route.options[p.id].name} · {p.num} 人 <ChevronRight/></button>)}
 <CityGallery/></>
 return <div className={'app'+(compact?' mini':'')}>
 <nav>
 <div className="brand"><button aria-label="切换侧栏" onClick={()=>reading?readSource(0):mode?H(0):M(!mini)}><Mark/><strong>RailMind</strong></button><button aria-label="折叠侧栏" onClick={()=>M(true)}><PanelLeft/></button></div>
 <button className="new" title="新建对话" onClick={fresh}><SquarePen/><span>新建对话</span></button>
 <button title="搜索会话" onClick={()=>{Q('');if(formal){setSearchHits(null);void runSearch('')}D('搜索会话')}}><Search/><span>搜索会话</span></button>
 <hr/>
 {nav.map((n,i)=>{const Icon=icons[i];return <button key={n} title={n} className={(page===i?'active ':'')+(i===4?'lab':'')} onClick={()=>{P(i);H(0);setVoice(false);readSource(0);setScene(0)}}><Icon/><span>{n}</span></button>})}
 <History entries={hist} active={active} open={openEntry} edit={(e,a)=>{setEditing(e);Q(e.title);D(a)}} status={formal?histStatus:undefined}/>
 <button className="info" title="关于 RailMind" onClick={()=>D('关于 RailMind')}><Info/><span>关于 RailMind</span></button>
 </nav>
 <main>
 <header className={home?'landing':''}><b>{!page&&title?title:nav[page]}</b><div className="grow"/>
 {!!studio&&<div className="planTools trTools">{[2,3,4].map(i=><button key={i} aria-pressed={page===i} onClick={()=>{P(i);H(0)}}>{nav[i]}</button>)}</div>}
 {!!entry&&<TripReview l={library} launch={launchLibrary}/>}
 {!!layout&&<Review c={compare} launch={launchCompare}/>}
 {!!planScene&&<div className="planTools">
    <select value={trip?.scene??-1} aria-label="规划场景" onChange={e=>launchPlan(sample(+e.target.value))}>
      <option value={-1} disabled>规划场景</option>{names.map((v,i)=><option value={i} key={i}>0{i+1}　{v}</option>)}
    </select>
    <button title="重置规划场景" onClick={()=>launchPlan(sample(trip?.scene??1))}><RotateCcw/></button>
 </div>}
 {review&&<div className="scenarioBar">
   <select aria-label="体验场景" value={scene} onChange={e=>launch(Number(e.target.value))}>
    <option value={0} disabled>体验场景</option>
    {scenes.map(([name],i)=><option key={name} value={i+1}>0{i+1}　{name}</option>)}
   </select>
   {scene===6&&<select aria-label="异常类型" value={failure} onChange={e=>launch(6,Number(e.target.value))}>{failures.map(([name],i)=><option key={name} value={i}>{name}</option>)}</select>}
   {!!scene&&<button title="重播场景" onClick={()=>launch(scene,failure)}><RotateCcw/>重播</button>}
 </div>}
 <span className="flag">模拟数据</span>
 {!page&&(current||trip)&&!reading&&!mode&&<button aria-label="打开画布" onClick={()=>H(1)}><PanelRight/></button>}
 </header>
 {page===1&&!review?<Trips l={library} resume={resume} start={fresh} orders={()=>{tickets.pick(library.items.find(p=>p.id===library.detail)?.order??'');P(2)}}/>:page===2?<Orders state={tickets} added={orders}/>:page===3?<Knowledge/>:page===4?<Lab last={last}/>:page?<div className="scroll"><div className="records"><button onClick={()=>P(0)}><ChevronLeft/> 返回对话</button><h2>{nav[page]}</h2>{records}</div></div>:home?<div className="home">{intro}</div>:
 <div className={compare.wide&&trip&&mode===2&&!reading?"work cpFull":"work"}>
 <Chat key={active} turns={turns} count={count} step={step} composer={composer}
  open={readSource} notice={F} change={revise} switchTo={(i,v)=>show(branch(snapshot(),i,v))}
  vote={(i,v)=>{T(old=>old.map((t,j)=>j===i?{...t,vote:v}:t));F(v?'反馈已记录在本次会话':'已撤销反馈')}}/>
 {reading?<Reader selected={reading} select={readSource} close={()=>readSource(0)}/> :!!mode&&(trip&&!querying?mode===2?<Compare key={'compare-'+active} c={compare} t={trip} id={active} back={()=>{compare.expand(false);H(1)}} adopt={adopt}/>:<Planner key={'planner-'+active} trip={trip} tab={H} width={width}
   resize={n=>W(Math.max(42,Math.min(61,n)))} commit={updateTrip} notice={F}
   saved={library.items.some(x=>x.t===trip)} save={()=>storeTrip(trip)}/>:panel)}
 </div>}
 {!page&&<footer>{home?'RailMind · 智能铁路出行助手　 /　 仅供原型体验，不产生真实订单':trip?'仅供交互体验 · 车次、时刻、价格与余票均为模拟数据':scene?scenes[scene-1][1]+'　·　模拟数据':'RailMind 可能出错，车次和政策请以铁路官方信息为准。'}</footer>}
 </main>
 {library.edit&&<LibraryDialog key={library.edit.kind} l={library} active={active} notice={F}/>}
 {toast&&<div role="status">{toast}</div>}
 <Dialog.Root open={!!dialog} onOpenChange={open=>{if(!open)D('')}}><Dialog.Portal><Dialog.Overlay className="overlay"/><Dialog.Content className="modal" aria-describedby={undefined}><Dialog.Title>{dialog}</Dialog.Title><Dialog.Close aria-label="关闭"><X/></Dialog.Close>
 {dialog==='搜索会话'?<><input autoFocus placeholder="搜索最近对话" value={search} onChange={e=>{const value=e.target.value;Q(value);if(formal)void runSearch(value)}}/>{formal?(searchHits===null?'搜索中…':searchHits.length?searchHits.map(item=>{
   const existing=hist.find(e=>e.serverId===item.id)
   const hit:Entry=existing?{...existing,title:item.title??existing.title,group:conversationGroup(item.updatedAt),updatedAt:item.updatedAt}:serverEntry(item)
   return <button key={item.id} className="history" onClick={()=>openEntry(hit)}>{hit.title}</button>
 }):'没有匹配的对话'):(links(search).length?links(search):'没有匹配的对话')}</>:editing&&(dialog==='重命名'||dialog==='删除')?<form onSubmit={e=>{
   e.preventDefault()
   if(dialog==='删除'||search.trim())void confirmEdit()
 }}>
 {dialog==='重命名'?<input autoFocus aria-label="会话名称" maxLength={60} value={search} onChange={e=>Q(e.target.value)}/>:<p>{formal?`删除「${editing.title}」？删除后无法恢复，会话消息与执行记录将一并清理。`:`删除「${editing.title}」？本次打开期间无法恢复。`}</p>}
 <button className="primary" disabled={!search.trim()}>确认{dialog}</button></form>:<><p>线路手册 · 在「我的行程」查看城市影集。点击新建对话回到首页。</p><p>{formal?'会话历史已保存到本机数据库；对话回复、行程与订单仍为本地演示数据。':'可试用六条精选路线往返、对比方案、修改人数、学生票咨询。数据仅保留在当前页面，尚未连接后端。'}</p></>}
 </Dialog.Content></Dialog.Portal></Dialog.Root>
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>)
