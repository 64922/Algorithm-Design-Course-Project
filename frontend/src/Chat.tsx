import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
import {ArrowDown,ArrowUpRight,BookOpen,ChevronDown,ChevronLeft,ChevronRight,Copy,Ellipsis,FileText,RotateCcw,SquarePen,ThumbsDown,ThumbsUp,TriangleAlert,X} from 'lucide-react'
import {Mark} from './Art'
import {clauses,source,type Turn} from './services/demo'
import {failures} from './services/dialogue'

type Props={
 turns:Turn[],count:number,step:number,composer:ReactNode,
 open:(n:number)=>void,notice:(s:string)=>void,
 change:(index:number,q:string,action:'edit'|'retry'|'regenerate')=>void,
 switchTo:(index:number,version:number)=>void,
 vote:(index:number,value:number)=>void
}
function Progress({turn,step}:{turn:Turn,step:number}){
 const active=step>=0&&step<turn.steps.length
 const failed=turn.failure!==undefined||!!turn.error
 const done=active?step:turn.finished??(failed?1:turn.steps.length)
 const [expanded,setExpanded]=useState(false)
 useEffect(()=>{if(!active)setExpanded(false)},[active])
 const label=active?turn.steps[step]+'…':failed?'执行中断':turn.stopped?'已停止':
   '已完成 '+done+' 项操作'+(turn.elapsed?' · '+turn.elapsed.toFixed(1)+' 秒':'')
 return <div className="progress">
   <button className={active?'working':''} aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
     <span className="railDot"/>{label}<ChevronDown/>
   </button>
   {expanded&&<ol>{turn.steps.map((s,i)=><li key={i} className={i<done?'done':active&&i===step?'now':''}>
     <i/>{s}<span>{i<done?'完成':active&&i===step?'进行中':failed&&i===done?'失败':active?'等待':'未执行'}</span>
   </li>)}</ol>}
 </div>
}

function Reply({text,open}:{text:string,open:Props['open']}){
 return <Markdown remarkPlugins={[gfm]} skipHtml components={{
   img:()=>null,
   a:({href,children})=>{
     const n=Number(href?.match(/^#ref([12])$/)?.[1])
     if(!n)return <>{children}</>
     const clause=clauses[n-1]
     return <button className="ref" aria-label={'引用 '+n} onClick={()=>open(n)}>
       {n}<span role="tooltip"><b>12306 · {clause.title}</b>“{clause.quote}”</span>
     </button>
   }
 }}>{text}</Markdown>
}

export function Reader({selected,close,select}:{selected:number,close:()=>void,select:Props['open']}){
 const button=useRef<HTMLButtonElement>(null)
 useEffect(()=>{
   button.current?.focus({preventScroll:true})
   function esc(e:KeyboardEvent){if(e.key==='Escape')close()}
   window.addEventListener('keydown',esc)
   return ()=>window.removeEventListener('keydown',esc)
 },[])
 return <aside className="reader" aria-label="来源阅读">
   <div className="flex items-center justify-between"><b><BookOpen/>　来源阅读</b><button ref={button} aria-label="关闭来源" onClick={close}><X/></button></div>
   <div className="publisher">中国铁路 12306　 /　 离线摘录</div>
   <h2>学生票购票说明</h2>
   <p>原页面未标明更新时间，办理前请核对官方原文。</p>
   {clauses.map((c,i)=><button key={i} className="clause" aria-pressed={selected===i+1} onClick={()=>select(i+1)}>
     <strong>0{i+1}　{c.title}</strong><blockquote>“{c.quote}”</blockquote><span>{c.note}</span>
   </button>)}
   <a href={source} target="_blank" rel="noreferrer">阅读 12306 原文 <ArrowUpRight/></a>
 </aside>
}

export function Chat({turns,count,step,composer,open,notice,change,switchTo,vote}:Props){
 const viewport=useRef<HTMLDivElement>(null),follow=useRef(true)
 const [away,setAway]=useState(false)
 const [edit,setEdit]=useState(-1),[text,setText]=useState('')
 const [more,setMore]=useState(-1)
 const running=count>=0
 useLayoutEffect(()=>{
   const el=viewport.current
   if(el&&follow.current)el.scrollTop=el.scrollHeight
 },[turns,count,step])
 useEffect(()=>{setEdit(-1);setMore(-1)},[running])
 function bottom(){
   const el=viewport.current!
   follow.current=true;setAway(false);el.scrollTop=el.scrollHeight
 }
 async function copy(value:string){
   try{await navigator.clipboard.writeText(value);notice('已复制')}
   catch{notice('剪贴板不可用，请选中文字复制')}
 }
 return <section className="chat">
   <div className="scroll" ref={viewport} onScroll={e=>{
     const el=e.currentTarget
     follow.current=el.scrollHeight-el.scrollTop-el.clientHeight<44
     setAway(!follow.current)
   }}>
    <div className="thread">{turns.map((t,i)=>{
      const live=running&&i===turns.length-1
      const pos=t.position??0
      let body=live?t.a.slice(0,count):t.a
      const pending=live&&step<t.steps.length&&!body
      // 表格整块呈现，避免分隔行或单元格在流式输出中反复改变宽度。
      const table=body.indexOf('\n|')
      if(live&&table>=0&&!body.includes('\n\n',table))body=body.slice(0,table)
      return <article key={i}>
       {edit===i?<form className="editBox" onSubmit={e=>{e.preventDefault();setEdit(-1);change(i,text.trim(),'edit')}}>
         <textarea autoFocus value={text} aria-label="编辑提问" onChange={e=>setText(e.target.value)} onKeyDown={e=>{if(e.key==='Escape')setEdit(-1)}}/>
         <div><button type="button" onClick={()=>setEdit(-1)}>取消</button><button className="applyEdit" disabled={!text.trim()||running}>保存并发送</button></div>
       </form>:<div className="askRow">
         <div className="askTools">
           <button title="复制提问" onClick={()=>copy(t.q)}><Copy/></button>
           <button title="编辑提问" disabled={running} onClick={()=>{setEdit(i);setText(t.q)}}><SquarePen/></button>
         </div>
         <div className="question">{t.q}</div>
       </div>}
       <div className="identity"><Mark/> RailMind {live&&<span aria-hidden className="busy"><i/><i/><i/></span>}</div>
       {!!t.steps.length&&<Progress turn={t} step={live?step:-1}/>}
       {t.failure!==undefined?<div className="fault" role="alert">
         <strong><TriangleAlert/> {failures[t.failure][0]}</strong><p>{failures[t.failure][1]}</p>
         <button disabled={running} onClick={()=>change(i,t.q,'retry')}><RotateCcw/>{t.failure===3?'放宽时间重新查询':'重新尝试'}</button>
       </div>:<>
         {!pending&&<div className="reply">{t.pendingReply&&!body&&<p className="pendingReply">暂无助手回复，可重新发送问题。</p>}<Reply text={body} open={open}/>{live&&<i/>}</div>}
         {t.stopped&&<div className="halt">已停止生成</div>}
         {t.error&&<div className="fault" role="alert">
           <strong><TriangleAlert/> {t.error.title}</strong><p>{t.error.message}</p>
           <button disabled={running} onClick={()=>change(i,t.q,'retry')}><RotateCcw/>重新尝试</button>
         </div>}
         {t.citation&&!live&&!t.stopped&&<button className="source" onClick={()=>open(1)}><FileText/>中国铁路 12306 · 2 处引用<ChevronRight/></button>}
         {!live&&!t.error&&<div className="actions">
           <button title="复制回答" onClick={()=>copy(t.a)}><Copy/></button>
           {[1,-1].map(v=><button key={v} title={v===1?'有帮助':'不满意'} aria-pressed={t.vote===v} onClick={()=>vote(i,t.vote===v?0:v)}>{v===1?<ThumbsUp/>:<ThumbsDown/>}</button>)}
           <button title="重新生成" disabled={running} onClick={()=>change(i,t.q,'regenerate')}><RotateCcw/></button>
           <button title="更多" aria-expanded={more===i} onClick={()=>setMore(more===i?-1:i)}><Ellipsis/></button>
           {more===i&&<button className="extra" onClick={()=>{setMore(-1);if(t.citation)open(1);else copy(t.q+'\n\n'+t.a)}}>{t.citation?'查看来源':'复制问答'}</button>}
         </div>}
       </>}
       {t.versions&&!live&&<div className="versions">
         <button title="上一版本" disabled={running||!pos} onClick={()=>switchTo(i,pos-1)}><ChevronLeft/></button>
         {pos+1} / {t.versions.length}
         <button title="下一版本" disabled={running||pos===t.versions.length-1} onClick={()=>switchTo(i,pos+1)}><ChevronRight/></button>
       </div>}
      </article>
    })}</div>
   </div>
   {away&&<button title="回到最新消息" className="jump" onClick={bottom}><ArrowDown/></button>}
   {composer}
 </section>
}
