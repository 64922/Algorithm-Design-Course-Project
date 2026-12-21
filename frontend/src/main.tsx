import React,{useEffect,useRef,useState} from 'react'
import {createRoot} from 'react-dom/client'
import {ArrowUp,ArrowUpRight,ArrowLeftRight,PanelLeft,SquarePen,Search,MapPinned,Tickets,BookOpen,FlaskConical,MessagesSquare,Mic,Square,Check,Bookmark,X,Minus,Plus,TrainFront,Info,CalendarDays,RotateCcw,ChevronRight,PanelRight,ChevronLeft} from 'lucide-react'
import {Chat,Reader} from './Chat'
import {CitationReader} from './CitationReader'
import {AppDialogs} from './AppDialogs'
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
import {ServerPlanner} from './planner/ServerPlanner'
import {ServerCompare} from './compare/ServerCompare'
import {useServerCompareView} from './compare/serverCompareState'
import {names,sample,type Trip} from './planner/model'
import {confirmation,openPlan,planScene} from './planner/conversation'
import {Mark} from './Art'
import type {Turn} from './services/demo'
import {CityGallery,CityPhoto} from './Cities'
import './style.css'

import {routes,type Route} from './services/routes'
import {History,seeds,type Entry} from './History'
import {Voice} from './Voice'
import {VoiceRecorder} from './VoiceRecorder'
import {HomeIntro} from './HomeIntro'
import {isFormalRuntime, type MessageSource} from './services/conversations'
import type {KnowledgeCitation} from './services/citations'
import {useConversationHistory} from './services/conversationHistory'
import {appendTranscript, degradedNotice, sourceAfterEdit, sourceAfterSend, sourceAfterTranscription} from './services/voice'
import {createActiveRun,requestCancel,startFormalRun,type ActiveRun,type FormalRunDeps} from './services/formalRun'
import {canvasFromTurns,canvasFromView,restoreTurnsFromBranchView} from './services/branches'
import {parseCanvasSnapshot} from './services/canvasSnapshot'
import {applyCanvasSnapshotView,buildBranchCanvasSnapshot} from './services/canvasSnapshotView'
import {branchVersionTurn,clearedRetryTurn,inPlaceRetryTurn} from './services/formalSubmission'
import {useServerCanvas} from './services/useServerCanvas'

const formal=isFormalRuntime(),studio=Number(location.pathname.match(/Studio-([234])[.]html$/)?.[1]??0),FORMAL_COUNT=1_000_000_000
const nav=['智能出行','我的行程','订单中心','铁路知识','算法实验室'],icons=[MessagesSquare,MapPinned,Tickets,BookOpen,FlaskConical]

function App(){
 const [mini,M]=useState(false), [page,P]=useState(0)
 const [turns,T]=useState<Turn[]>([]),[input,I]=useState(''),[mode,H]=useState(0)
 const [id,S]=useState(0),[num,N]=useState(2)
 const [dialog,D]=useState(''),[search,Q]=useState(''),[count,C]=useState(-1)
 const [trip,setTrip]=useState<Trip>()
 const serverCanvas=useServerCanvas(()=>H(prev=>prev||1))
 const serverCompare=useServerCompareView()
 const tickets=useTickets(),[orders,addOrders]=useState<Trip[]>([])
 const pendingOrder=useRef<Trip|undefined>(undefined)
 const compare=useCompare(),library=useLibrary()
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
 function adoptServer(){H(1);serverCompare.setWide(false);F('已采用方案，行程已更新')}
 function updateTrip(t:Trip){
   compare.clearSelection()
   pendingOrder.current=undefined;setTrip(t);N(t.riders.length)
   Y(old=>old.map(e=>e.key===active?{...e,title:t.name}:e))
 }
 const [width,W]=useState(review?51:54),[toast,F]=useState(''),field=useRef<HTMLTextAreaElement>(null)
 const [scene,setScene]=useState(initialScene)
 const [failure,setFailure]=useState(0)
 const [reading,readSource]=useState(0)
 const [citationReader,setCitationReader]=useState<{index:number;citations:KnowledgeCitation[]}|null>(null)
 const openSource=(n:number,citations?:KnowledgeCitation[])=>{if(citations?.length){setCitationReader({index:n,citations});readSource(0)}else{setCitationReader(null);readSource(n)}}
 const [step,setStep]=useState(0),[slowTasks,slow]=useState(false),start=useRef(0)
 const snapshot=():Branch=>({turns,context:{trip,route:current,id,num,mode}})
 function canvasSnapshot():Record<string,unknown>{return buildBranchCanvasSnapshot(trip,current,id,num,mode,serverCanvas.snapshot())}
 function applyCanvasSnapshot(raw:unknown,onlyNewer=false){
   const v=parseCanvasSnapshot(raw);if(!v){F('画布快照格式不正确，已忽略');return}
   applyCanvasSnapshotView(v,{formal,onlyNewer,setTrip,setRoute:setCurrent,setId:S,setNum:N,setMode:H,notice:F,maxRevision:serverCanvas.maxRevision,restore:serverCanvas.restoreCanvasView})
 }
 function begin(long=false){
   start.current=performance.now();slow(long);setStep(0);C(0)
 }
 function show(b:Branch){
   pendingOrder.current=undefined
   const {route,id,num,mode}=b.context
   T(b.turns);setTrip(b.context.trip);setCurrent(route);S(id);N(num);H(mode);readSource(0);setCitationReader(null);setVoice(false);setVoiceNotice('');updateSource('text');C(-1)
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
 function resetForRun(){
   readSource(0);setCitationReader(null);setVoice(false);setVoiceNotice('');updateSource('text');P(0);D('');Q('');F('')
 }
 function revise(index:number,q:string,action:'edit'|'retry'|'regenerate'){
   if(running)return
   const old=turns[index]
   if(formal){
     if(!old)return
     if(action==='retry'&&old.branchTarget&&old.branchAction&&!old.userMessageId){
       const target=old.branchTarget,retryAction=old.branchAction
       T(oldTurns=>oldTurns.map((turn,i)=>i===index?clearedRetryTurn(old):turn))
       resetForRun()
       const run=createActiveRun(active||0,index,'text',{
         branchRequest:{targetMessageId:target,action:retryAction,content:old.branchContent},
         canvas:canvasSnapshot(),
       })
       activeRunRef.current=run;setStep(0);C(FORMAL_COUNT)
       void startFormalRun(run,old.q,formalDeps())
       return
     }
     if(action==='retry'&&!old.versions&&index===turns.length-1){
       const draft=input
       if(!old.userMessageId)sendFormal(q,false,true,index)
       else sendFormal(q,false,true)
       I(draft)
       return
     }
     const target=old.userMessageId
     if(!target){F('当前消息尚未关联执行记录，请稍后重试');return}
     if(action==='edit'&&!q.trim())return
     const newQuestion=action==='edit'?q.trim():old.q
     T(oldTurns=>[...oldTurns.slice(0,index),branchVersionTurn(old,q,action,target)])
     resetForRun()
     const run=createActiveRun(active||0,index,'text',{
       branchRequest:{
         targetMessageId:target,
         action:action==='edit'?'edit':action==='retry'?'retry':'regenerate',
         content:action==='edit'?q.trim():undefined,
       },
       canvas:canvasSnapshot(),
     })
     activeRunRef.current=run
     setStep(0);C(FORMAL_COUNT)
     void startFormalRun(run,newQuestion,formalDeps())
     return
   }
   if(old.failure===5&&action==='retry'){setVoice(true);return}
   const before=action==='edit'?(old.before??empty):index===turns.length-1?snapshot().context:old.before??empty
   const prefix=turns.slice(0,index)
   const result=respond(q,before,prefix,undefined,undefined,action==='regenerate'&&(old.position??0)%2===0)
   const replacement={turns:result.turns.slice(index),context:result.context}
   if(action==='retry'&&index===turns.length-1)show(result)
   else show(branch(snapshot(),index,undefined,replacement))
   begin()
 }
 function formalDeps():FormalRunDeps{
   return {
     getCurrent:()=>activeRunRef.current,
     setCurrent:run=>{activeRunRef.current=run},
     setTurns:T,
     setStep,
     endRun:()=>C(-1),
     submitMessage,
     submitVersion,
     loadMessages,
     refreshPlan:async key=>{const canvas=canvasFromView(await loadBranchView(key));if(canvas)applyCanvasSnapshot(canvas,true);const sid=hist.find(e=>e.key===key)?.serverId;if(sid)await serverCanvas.resyncCanvas(sid)},
     applyCanvas:(next,meta)=>{if(meta?.entryKey!==undefined&&meta.entryKey!==activeKeyRef.current)return;if(meta?.runId&&activeRunRef.current?.runId&&activeRunRef.current.runId!==meta.runId)return;if(serverCanvas.applyCanvas(next,{allowNewPlan:meta?.allowNewPlan===true}))H(prev=>prev||1)},
     notify:F,
     activeKey:()=>activeKeyRef.current,
   }
 }
 async function switchFormalBranch(index:number,version:number){
   const turn=turns[index]
   if(!turn?.turnId)return
   const key=active
   try{
     const view=await selectBranch(key,turn.turnId,version,canvasSnapshot())
     if(activeKeyRef.current!==key)return
     const restored=restoreTurnsFromBranchView(view)
     T(restored)
     readSource(0);setCitationReader(null);setVoice(false);setVoiceNotice('');updateSource('text');C(-1)
     const canvas=canvasFromTurns(restored)
     if(canvas)applyCanvasSnapshot(canvas)
   }catch(error){F(error instanceof Error&&error.message?error.message:'切换版本失败，请稍后重试')}
 }
 function abortActiveRun(){
   const run=activeRunRef.current
   activeRunRef.current=null
   if(run)run.controller.abort()
   C(-1)
 }
 function sendFormal(raw:string,reset=false,writeGuard=false,retryIndex?:number){
   if(running)return
   if(formal&&mode===2&&compareRef.current?.(raw)){I('');return}
   const inPlace=retryIndex!==undefined
   const messageSource=reset?'text':sourceRef.current
   updateSource(sourceAfterSend());setVoiceNotice('')
   let entryKey=reset&&!inPlace?0:(active||0)
   if(!entryKey){
     entryKey=++sequence.current
     setActive(entryKey)
     Y(old=>[{key:entryKey,title:'新对话',group:'今天',q:raw,updatedAt:new Date().toISOString()},...old])
   }
   const freshConversation=!inPlace&&(reset||entryKey!==active)
   const turnIndex=inPlace?retryIndex:(freshConversation?0:turns.length)
   if(inPlace){
     T(old=>old.map((turn,i)=>i===retryIndex?inPlaceRetryTurn(turn,raw):turn))
   }else T(old=>freshConversation?[{q:raw,a:'',steps:[]}]:[...old,{q:raw,a:'',steps:[]}])
   setScene(0);resetForRun();I('')
   const run=createActiveRun(entryKey,turnIndex,messageSource,{canvas:canvasSnapshot(),writeGuard})
   activeRunRef.current=run
   setStep(0)
   C(FORMAL_COUNT)
   void startFormalRun(run,raw,formalDeps())
 }
 function interrupted(){
   return turns.map(t=>t===last?{...t,stopped:true,a:t.a.slice(0,count),finished:Math.min(step,t.steps.length)}:t)
 }
 const running=count>=0,compact=mini||!!mode||!!reading||!!citationReader, home=!page&&!turns.length
 type Plan={route:Route,id:number,num:number}
 const [saved,B]=useState<Plan[]>([{route:routes[0],id:0,num:2}])
 const [current,setCurrent]=useState<Route>(),[voice,setVoice]=useState(false),[voiceNotice,setVoiceNotice]=useState('')
 const pendingFocus=useRef(false)
 const sourceRef=useRef<MessageSource>('text')
 function updateSource(next:MessageSource){sourceRef.current=next}
 const [active,setActive]=useState(0)
 useEffect(()=>{if(!voice&&pendingFocus.current){pendingFocus.current=false;field.current?.focus()}},[voice])
 useEffect(()=>{
   serverCompare.reset()
   if(!layout){compare.clearSelection();compare.expand(false);compare.scores(false);compare.details(true)}
 },[active])
 const [editing,setEditing]=useState<Entry>(),sequence=useRef(0)
 const activeRunRef=useRef<ActiveRun|null>(null),compareRef=useRef<((text:string)=>boolean)|null>(null)
 const activeKeyRef=useRef(active)
 useEffect(()=>{activeKeyRef.current=active},[active])
 useEffect(()=>()=>{activeRunRef.current?.controller.abort()},[])
 const {hist,setHist:Y,histStatus,searchHits,setSearchHits,loadHistory,submitMessage,submitVersion,loadMessages,loadBranchView,selectBranch,saveFeedback,runSearch,openServerConversation,serverIdFor,entryForSearch,deleteServerEntry,renameServerEntry}=useConversationHistory(formal,sequence,{
   notify:message=>F(message),
   rememberCurrent:()=>remember(),
   onOpenRestored:(entry,restored)=>{
     setActive(entry.key)
     show({turns:restored,context:empty})
     const canvas=canvasFromTurns(restored)
     if(canvas)applyCanvasSnapshot(canvas)
     if(entry.serverId)void serverCanvas.resyncCanvas(entry.serverId,{allowNewPlan:true})
     P(0);D('');Q('');I('');C(-1)
   },
 })
 async function confirmEdit(){
   if(!editing)return
   const name=search.trim()
   if(dialog==='删除'){
     if(formal&&serverIdFor(editing)){
       if(await deleteServerEntry(editing,active,fresh))D('')
     }else{
       if(active===editing.key)fresh()
       Y(old=>old.filter(x=>x.key!==editing.key))
       D('')
     }
     return
   }
   if(!name)return
   if(formal&&serverIdFor(editing)){
     if(await renameServerEntry(editing,name))D('')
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
   pendingOrder.current=undefined;remember();abortActiveRun();setScene(0);readSource(0);setCitationReader(null);setTrip(undefined);setCurrent(undefined);setActive(0);setVoice(false);setVoiceNotice('');updateSource('text');serverCanvas.clearCanvas();serverCompare.reset()
   T([]);I('');N(2);S(0);M(false);H(0);P(0);C(-1);D('');F('')
 }
 function openEntry(e:Entry){
   pendingOrder.current=undefined;readSource(0);setCitationReader(null);setScene(0);setVoiceNotice('');updateSource('text')
   if(e.key===active){P(0);if(current||trip)H(1);D('');return}
   if(formal){abortActiveRun();void openServerConversation(e);return}
   if(!e.turns){send(e.q,true,undefined,undefined,e.key);return}
   remember();setActive(e.key);setTrip(e.trip);setCurrent(e.route);setVoice(false)
   T(e.turns);S(e.id??0);N(e.num??2);H(e.mode??0);P(0);D('');C(-1);I(e.draft??'')
 }
 function send(raw:string,reset=false,pick?:number,people?:number,key?:number){
   const q=raw.trim();if(!q)return
   if(formal){sendFormal(q,reset);return}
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
     if(!key)Y(old=>[{key:next,title:r?r.from+'至'+r.to+'周末旅行':q,group:'今天',q},...old])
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
   if(voice){pendingFocus.current=true;return}
   requestAnimationFrame(()=>field.current?.focus())
 }
 const links=(filter:string)=>hist.filter(x=>x.title.includes(filter)).map(e=>
   <button key={e.key} className="history" onClick={()=>openEntry(e)}>{e.title}</button>)
 const last=turns.at(-1),item=options[id],total=num*item.price*2
 useEffect(()=>{if(!toast)return;const t=setTimeout(()=>F(''),2200);return()=>clearTimeout(t)},[toast])
 useEffect(()=>{
  if(!running||!last||formal)return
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
   if(formal){
     const run=activeRunRef.current
     if(!run)return
     run.stopping=true
     if(run.runId)void requestCancel(run,formalDeps())
     return
   }
   const context=querying?last.before??empty:snapshot().context
   show({turns:interrupted(),context})
 }
 const composer=<div className="composer">
  {voice?(formal?<VoiceRecorder onCancel={()=>setVoice(false)} onComplete={result=>{setVoice(false);updateSource(sourceAfterTranscription());setVoiceNotice(degradedNotice(result)??'');fill(appendTranscript(input,result.text.trim()))}}/>:<Voice finish={accept=>{setVoice(false);if(accept){if(last?.failure===5){T(turns.map(t=>t===last?{...t,steps:[],failure:undefined,a:'示例转写已填入输入框，请检查后发送。'}:t));fill(input+'，两个人从成都出发。')}else fill(input+route.prompt)}}}/>):<><textarea aria-label="出行需求" ref={field} rows={2} placeholder="描述你的出行计划，或问我铁路出行问题…" value={input} onChange={e=>{const value=e.target.value;I(value);if(formal)updateSource(sourceAfterEdit(sourceRef.current,value))}}
  onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();if(!running)send(input)}}}/>
  <div className="flex items-center justify-end gap-2">
   <button title={formal?'语音听写':'语音听写演示'} aria-label={formal?'语音听写':'语音听写演示'} disabled={running} onClick={()=>{if(formal)setVoiceNotice('');setVoice(true)}}><Mic/></button>
   <button className="send" aria-label={running?'停止生成':'发送消息'} disabled={!running&&!input.trim()} onClick={()=>running?stop():send(input)}>{running?<Square size={15} fill="white"/>:<ArrowUp/>}</button>
  </div></>}
  {!voice&&voiceNotice&&<div className="voiceStatus" role="status">{voiceNotice}</div>}</div>
 const intro=<HomeIntro composer={composer} formal={formal} input={input} voice={voice} dialog={dialog} fill={fill} send={send} updateSource={updateSource} suggestions={suggestions}/>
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
 <div className="brand"><button aria-label="切换侧栏" onClick={()=>reading?readSource(0):citationReader?setCitationReader(null):mode?H(0):M(!mini)}><Mark/><strong>RailMind</strong></button><button aria-label="折叠侧栏" onClick={()=>M(true)}><PanelLeft/></button></div>
 <button className="new" title="新建对话" onClick={fresh}><SquarePen/><span>新建对话</span></button>
 <button title="搜索会话" onClick={()=>{Q('');if(formal){setSearchHits(null);void runSearch('')}D('搜索会话')}}><Search/><span>搜索会话</span></button>
 <hr/>
 {nav.map((n,i)=>{const Icon=icons[i];return <button key={n} title={n} className={(page===i?'active ':'')+(i===4?'lab':'')} onClick={()=>{P(i);H(0);setVoice(false);setVoiceNotice('');updateSource('text');readSource(0);setCitationReader(null);setScene(0)}}><Icon/><span>{n}</span></button>})}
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
 {!page&&(current||trip||(formal&&serverCanvas.canvas))&&!reading&&!citationReader&&!mode&&<button aria-label="打开画布" onClick={()=>H(1)}><PanelRight/></button>}
 </header>
 {page===1&&!review?<Trips l={library} resume={resume} start={fresh} orders={()=>{tickets.pick(library.items.find(p=>p.id===library.detail)?.order??'');P(2)}}/>:page===2?<Orders state={tickets} added={orders}/>:page===3?<Knowledge/>:page===4?<Lab last={last}/>:page?<div className="scroll"><div className="records"><button onClick={()=>P(0)}><ChevronLeft/> 返回对话</button><h2>{nav[page]}</h2>{records}</div></div>:home?<div className="home">{intro}</div>:
 <div className={(formal?serverCompare.wide:compare.wide)&&(formal?!!serverCanvas.canvas:!!trip)&&mode===2&&!reading&&!citationReader?"work cpFull":"work"}>
 <Chat key={active} turns={turns} count={count} step={step} composer={composer}
  open={openSource} notice={F} change={revise} switchTo={(i,v)=>formal?void switchFormalBranch(i,v):show(branch(snapshot(),i,v))}
  vote={(i,v)=>{
    const turn=turns[i]
    if(!turn)return
    const nextVote=(turn.vote??0)===v?0:v
    if(formal){
      if(!turn.assistantMessageId){F('该回答尚未持久化，暂时无法保存反馈');return}
      const value=nextVote===1?'UP':nextVote===-1?'DOWN':null
      void saveFeedback(active,turn.assistantMessageId,value).then(()=>{
        T(old=>old.map((item,j)=>j===i?{...item,vote:nextVote}:item))
        F(nextVote?'反馈已记录在本次会话':'已撤销反馈')
      }).catch(error=>F(error instanceof Error&&error.message?error.message:'反馈保存失败，请稍后重试'))
      return
    }
    T(old=>old.map((t,j)=>j===i?{...t,vote:nextVote}:t));F(nextVote?'反馈已记录在本次会话':'已撤销反馈')
  }}/>
 {citationReader?<CitationReader citations={citationReader.citations} selectedIndex={citationReader.index} select={index=>setCitationReader({...citationReader,index})} close={()=>setCitationReader(null)}/> : reading?<Reader selected={reading} select={readSource} close={()=>readSource(0)}/> :!!mode&&(formal&&serverCanvas.canvas?(mode===2?<ServerCompare canvas={serverCanvas.canvas} view={serverCompare} interpreterRef={compareRef} adopt={adoptServer} notice={F}
   back={()=>{serverCompare.setWide(false);H(1)}} commitCanvas={next=>{if(serverCanvas.applyCanvas(next))H(prev=>prev||1)}} onRetry={()=>{const sid=hist.find(e=>e.key===active)?.serverId;if(sid)void serverCanvas.resyncCanvas(sid,{allowNewPlan:true})}}/>:<ServerPlanner canvas={serverCanvas.canvas} tab={H} width={width}
   resize={n=>W(Math.max(42,Math.min(61,n)))} commitCanvas={next=>{if(serverCanvas.applyCanvas(next))H(prev=>prev||1)}} notice={F}/>):trip&&!querying?mode===2?<Compare key={'compare-'+active} c={compare} t={trip} id={active} back={()=>{compare.expand(false);H(1)}} adopt={adopt}/>:<Planner key={'planner-'+active} trip={trip} tab={H} width={width}
   resize={n=>W(Math.max(42,Math.min(61,n)))} commit={updateTrip} notice={F}
   saved={library.items.some(x=>x.t===trip)} save={()=>storeTrip(trip)}/>:panel)}
 </div>}
 {!page&&<footer>{home?'RailMind · 智能铁路出行助手　 /　 仅供原型体验，不产生真实订单':trip?'仅供交互体验 · 车次、时刻、价格与余票均为模拟数据':scene?scenes[scene-1][1]+'　·　模拟数据':'RailMind 可能出错，车次和政策请以铁路官方信息为准。'}</footer>}
 </main>
 {library.edit&&<LibraryDialog key={library.edit.kind} l={library} active={active} notice={F}/>}
 {toast&&<div role="status">{toast}</div>}
 <AppDialogs dialog={dialog} search={search} setSearch={Q} formal={formal} searchHits={searchHits} entryForSearch={entryForSearch} openEntry={openEntry} runSearch={runSearch} editing={editing} confirmEdit={()=>void confirmEdit()} links={links} close={()=>D('')}/>
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>)
