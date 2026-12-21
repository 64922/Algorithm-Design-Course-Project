import {useEffect,useRef,useState,type FormEvent} from 'react'
import {BookOpen,ArrowUpRight,Search,Send,Bookmark,Library} from 'lucide-react'
import {source} from '../services/demo'
import {isFormalRuntime} from '../services/conversations'
import {CitationMarkdown} from '../CitationView'
import {askKnowledge,getKnowledge,listKnowledge,type KnowledgeAskResult,type KnowledgeCategory,type KnowledgeDetail,type KnowledgeHistoryTurn,type KnowledgeListItem} from '../services/knowledge'
import type {KnowledgeCitation} from '../services/citations'
const rules='https://mobile.12306.cn/otsmobile/h5/otsbussiness/info/transportationRules.html'
export const articles=[
 ['退票','列车已经开了，还能退票吗？','第四十五条','普通退票应在票面列车开车前办理。已托运行李的，还要先取消行李托运。','遇到停运、自然灾害等特殊情况时，需要进一步核实原因及铁路公告。','开车 晚了 迟到 退款 手续费'],
 ['改签','改签能换到第二天吗？','第二十八条','先核对原车开车时间、目标日期和余票。一般可办理一次改签，是否收费与办理时点和目标日期有关。','如果要换到站，需同时核对办理时限及托运行李状态。','换车 改时间 换到站 改期'],
 ['改签','在哪里可以办理改签？','第二十九条','可通过车站售票窗口、12306 网站或支持改签的自助设备办理。','证件类型与支付方式可能限制线上办理，请核对原票的支付方式。','渠道 在线 窗口 改票'],
 ['学生票','学生优惠票需要核验吗？','优惠资质核验','每学年乘车前需完成学生优惠资质核验，可在线或到车站办理。','请核对学生证登记的优惠区间与本次行程是否相符。','学生证 优惠区间 学生优惠'],
 ['乘车','进站时需要核对什么？','第十九条','实名制查验会核对车票及有效身份证件。','请确认携带购票时使用的有效证件。','实名 身份证 检票'],
 ['退票','因特殊情况不能按票面乘车怎么办？','第三十三条','因铁路运输企业责任或自然灾害等特殊情况无法按票面乘车时，铁路应作出必要安排。','符合本条的退票按特殊情形办理，不能直接套用普通退票费率。','停运 自然灾害 异常'],
 ['报销','改签费可以申请电子发票吗？','第五十六条','通过 12306 网站或车站窗口代办票务后，可在车站窗口申请相应铁路电子发票。','请确认代办渠道及需要的票据类型。','代办 发票 报销凭证']
]
export function matches(q:string){
 const terms=q.trim().replace(/[，。？！?\s]/g,'')
 return articles.map(([c,title,ref,,,k],i)=>{
 const text=[c,title,ref,k].join(' ')
 const grams=new Set(Array.from(terms,(_,j)=>terms.slice(j,j+2)).filter(g=>g.length===2))
 return {i,score:terms.length<2?Number(text.includes(terms)):[...grams].filter(g=>text.includes(g)).length}
 }).filter(x=>x.score).sort((a,b)=>b.score-a.score)
}
function OfflineKnowledge(){
 const [cat,choose]=useState('全部'),[q,type]=useState(''),[question,ask]=useState(''),[id,open]=useState(0)
 const rows=matches(q).filter(x=>cat==='全部'||articles[x.i][0]===cat)
 const current=rows.find(x=>x.i===id)??rows[0]
 const a=current&&articles[current.i]
 const student=a?.[0]==='学生票'
 return <div className="sx scroll"><div className="sxWrap">
 <div className="sxAsk"><div><h2>铁路出行，有什么想了解的？</h2><p>从条款中查找答案，逐条核对出处</p></div><Library/>
 <form onSubmit={e=>{e.preventDefault();choose('全部');type(question);open(-1)}}><Search/><input aria-label="铁路提问" placeholder="例如，列车已经开了还能退票吗？" value={question} onChange={e=>ask(e.target.value)}/><button className="sxBlue"><Send/>提问</button></form></div>
 <div className="sxTabs">{['全部',...new Set(articles.map(a=>a[0]))].map(c=><button key={c} aria-pressed={cat===c} onClick={()=>{choose(c);type('');ask('');open(-1)}}>{c}</button>)}</div>
 {!a?<div className="sxBox">当前示例库未找到足够依据，无法给出确定答复。<button onClick={()=>{type('');ask('')}}>查看全部条款</button></div>:
 <div className="sxSplit sxDocs"><div className="sxList">{rows.map(({i})=><button key={i} aria-pressed={i===current.i} onClick={()=>open(i)}><Bookmark/><span><b>{articles[i][1]}</b><small>{articles[i][0]} · {articles[i][2]}</small></span></button>)}</div>
 <article className="sxBox sxRead"><small>{q?'相关解答':'知识条目'}　/　{a[0]}</small><h2>{a[1]}</h2><p>{a[3]}</p>
 <blockquote>{a[4]}</blockquote><h3><BookOpen/>条款出处</h3>
 <a href={student?source:rules} target="_blank" rel="noreferrer">{student?'12306 学生优惠票说明':'铁路旅客运输规程'} · {a[2]} <ArrowUpRight/></a>
 <small>原文更新时间未标注 · 本地示例摘要，办理前请核对原文</small>
 <h3>继续了解</h3>{articles.map((b,i)=>i!==current.i&&(b[0]===a[0]||i===0||i===1)?<button key={i} onClick={()=>{type('');ask('');choose('全部');open(i)}}>{b[1]} <ArrowUpRight/></button>:null)}</article></div>}
 </div></div>
}
function errorText(error:unknown){
 return error instanceof Error&&error.message?error.message:'请求失败，请稍后重试'
}
const askStatusLabels:Record<string,string>={
 ANSWERED:'已核验答复',NEEDS_CLARIFICATION:'需补充个案条件',CONFLICT:'条款存在冲突',
 NO_EVIDENCE:'证据不足',UNAVAILABLE:'知识服务暂不可用',BLOCKED:'答复未通过核验',FAILED:'生成失败'
}
function FormalKnowledge(){
 const [categories,setCategories]=useState<KnowledgeCategory[]>([])
 const [items,setItems]=useState<KnowledgeListItem[]>([])
 const [cat,setCat]=useState('全部')
 const [question,setQuestion]=useState('')
 const [q,setQ]=useState('')
 const [selectedId,setSelectedId]=useState<string|null>(null)
 const [version,setVersion]=useState<string|undefined>(undefined)
 const [citationPin,setCitationPin]=useState<{documentId:string;version:string;chunkId:string;title:string}|null>(null)
 const citationPinRef=useRef(citationPin)
 citationPinRef.current=citationPin
 const detailId=citationPin?.documentId??selectedId
 const detailVersion=citationPin?citationPin.version:version
 const [detail,setDetail]=useState<KnowledgeDetail|null>(null)
 const [listStatus,setListStatus]=useState<'loading'|'ready'|'error'>('loading')
 const [listError,setListError]=useState('')
 const [listRetry,setListRetry]=useState(0)
 const [detailStatus,setDetailStatus]=useState<'idle'|'loading'|'ready'|'error'>('idle')
 const [detailError,setDetailError]=useState('')
 const [detailRetry,setDetailRetry]=useState(0)
 const [askResult,setAskResult]=useState<KnowledgeAskResult|null>(null)
 const [askStatus,setAskStatus]=useState<'idle'|'loading'|'error'>('idle')
 const [askError,setAskError]=useState('')
 const [lastAsk,setLastAsk]=useState<{question:string;history:KnowledgeHistoryTurn[]}|null>(null)
 const askHistory=useRef<KnowledgeHistoryTurn[]>([])
 const askToken=useRef(0)
 useEffect(()=>{
  let cancelled=false
  setListStatus('loading')
  setListError('')
  void listKnowledge({category:cat==='全部'?undefined:cat,q}).then(data=>{
   if(cancelled)return
   setCategories(data.categories)
   setItems(data.items)
   setListStatus('ready')
   setSelectedId(prev=>{
    if(citationPinRef.current)return prev
    return prev&&data.items.some(item=>item.id===prev)?prev:(data.items[0]?.id??null)
   })
  }).catch(error=>{
   if(cancelled)return
   setItems([])
   if(!citationPinRef.current)setSelectedId(null)
   setDetail(null)
   setListStatus('error')
   setListError(errorText(error))
  })
  return ()=>{cancelled=true}
 },[cat,q,listRetry])
 useEffect(()=>{
  if(!detailId){
   setDetail(null)
   setDetailStatus('idle')
   setDetailError('')
   return
  }
  let cancelled=false
  setDetailStatus('loading')
  setDetailError('')
  void getKnowledge(detailId,detailVersion).then(data=>{
   if(cancelled)return
   setDetail(data)
   setDetailStatus('ready')
  }).catch(error=>{
   if(cancelled)return
   setDetail(null)
   setDetailStatus('error')
   setDetailError(errorText(error))
  })
  return ()=>{cancelled=true}
 },[detailId,detailVersion,detailRetry])
 function runAsk(query:{question:string;history:KnowledgeHistoryTurn[]}){
  const token=++askToken.current
  setLastAsk(query)
  setAskStatus('loading')
  setAskError('')
  setAskResult(null)
  void askKnowledge(query).then(result=>{
   if(token!==askToken.current)return
   setAskResult(result)
   setAskStatus('idle')
   askHistory.current=[...query.history,{role:'user' as const,content:query.question},{role:'assistant' as const,content:result.answer}].slice(-12)
  }).catch(error=>{
   if(token!==askToken.current)return
   setAskStatus('error')
   setAskError(errorText(error))
  })
 }
 function clearAsk(){
  askToken.current+=1
  setAskResult(null);setAskStatus('idle');setAskError('');setLastAsk(null);askHistory.current=[]
 }
 function chooseCategory(next:string){
  setCat(next);setQ('');setQuestion('');setSelectedId(null);setCitationPin(null);setDetail(null);setVersion(undefined);clearAsk()
 }
 function submitQuestion(event:FormEvent<HTMLFormElement>){
  event.preventDefault()
  const text=question.trim()
  if(!text)return
  setCat('全部');setQ(text);setSelectedId(null);setCitationPin(null);setDetail(null);setVersion(undefined)
  runAsk({question:text,history:[...askHistory.current]})
 }
 function openItem(id:string){
  setCitationPin(null);setSelectedId(id);setVersion(undefined)
 }
 function openCitation(citations:KnowledgeCitation[],index:number){
  const citation=citations[index-1]
  if(!citation)return
  setCat('全部');setQ('')
  setCitationPin({documentId:citation.documentId,version:citation.version,chunkId:citation.chunkId,title:citation.title})
  setSelectedId(citation.documentId)
  setVersion(citation.version)
  setDetail(null)
 }
 function selectVersion(next:string){
  setCitationPin(null);setVersion(next)
 }
 const anyError=listStatus==='error'
 const a=detail
 const sectionNames=new Map((a?.chunks??[]).map(chunk=>[chunk.id,chunk.section]))
 const related=items.filter(item=>item.id!==selectedId&&a&&(item.category===a.category||item.id===items[0]?.id)).slice(0,3)
 return <div className="sx scroll"><div className="sxWrap">
 <div className="sxAsk"><div><h2>铁路出行，有什么想了解的？</h2><p>从条款中查找答案，逐条核对出处</p></div><Library/>
 <form onSubmit={submitQuestion}><Search/><input aria-label="铁路提问" placeholder="例如，列车已经开了还能退票吗？" value={question} onChange={e=>setQuestion(e.target.value)}/><button className="sxBlue"><Send/>提问</button></form></div>
 <div className="sxTabs">{['全部',...categories.map(item=>item.name)].map(c=><button key={c} type="button" title={c==='全部'?'全部':(()=>{const found=categories.find(item=>item.name===c);return found?`${found.documentCount} 篇文档，${found.availableCount} 篇可用`:undefined})()} aria-pressed={cat===c} onClick={()=>chooseCategory(c)}>{c}</button>)}</div>
 {askStatus==='loading'&&<div className="sxBox sxAnswer" role="status">正在检索已核验资料并生成答复…</div>}
 {askStatus==='error'&&<div className="sxBox sxAnswer sxNotice" role="alert">知识问答失败：{askError}<button type="button" onClick={()=>lastAsk&&runAsk(lastAsk)}>重试</button></div>}
 {askResult&&<article className="sxBox sxAnswer" aria-label="知识问答答复" aria-live="polite">
  <small>知识问答 · {askStatusLabels[askResult.status]??askResult.status}</small>
  <div className="sxAnswerBody"><CitationMarkdown text={askResult.answer} citations={askResult.citations} open={(index,citations)=>openCitation(citations??askResult.citations,index)}/></div>
  {askResult.citations.length>0&&<div className="sxAnswerSources"><small>已核验出处（点击标注或下方条目可回读原文）</small><div className="sxVersions">{askResult.citations.map(citation=><button key={`${citation.index}-${citation.chunkId}`} type="button" onClick={()=>openCitation(askResult.citations,citation.index)}>引用 {citation.index} · {citation.title} · {citation.version}</button>)}</div></div>}
 </article>}
 {listStatus==='loading'&&<div className="sxBox" role="status">正在加载知识条目…</div>}
 {anyError&&<div className="sxBox" role="alert">加载知识条目失败：{listError}<button type="button" onClick={()=>setListRetry(value=>value+1)}>重试</button></div>}
 {listStatus==='ready'&&!items.length&&<div className="sxBox">当前知识库未找到足够依据，无法给出确定答复。<button type="button" onClick={()=>chooseCategory('全部')}>查看全部条款</button></div>}
 {listStatus==='ready'&&items.length>0&&<div className="sxSplit sxDocs">
 <div className="sxList">{items.map(item=><button key={item.id} type="button" aria-pressed={item.id===selectedId} onClick={()=>openItem(item.id)}><Bookmark/><span><b>{item.title}</b><small>{item.category} · {item.version}{!item.available?' · 不可用':''}</small></span></button>)}</div>
 <article className="sxBox sxRead">
 {detailStatus==='loading'&&<p role="status">正在加载文档原文…</p>}
 {detailStatus==='error'&&<div role="alert"><p>{citationPin?`引用的历史版本 ${citationPin.version}（${citationPin.title}）不可用：${detailError}。`:`加载文档原文失败：${detailError}`}</p><button type="button" onClick={()=>setDetailRetry(value=>value+1)}>重试</button></div>}
 {detailStatus==='ready'&&a&&<>
 <small>{q?'相关解答':'知识条目'}　/　{a.category}</small><h2>{a.title}</h2>
 <div className="sxTags" aria-label="关键词">{a.keywords.map(keyword=><span key={keyword} className="sxTag">{keyword}</span>)}</div>
 {!a.available&&<div className="sxNotice" role="status">该版本当前不可用：{a.unavailableReason??'未说明原因'}。{a.chunks.length?'以下为已核验的历史原文，仅供参考。':'未展示原文片段。'}</div>}
 {a.chunks.length>0&&<div className="sxChunks">{a.chunks.map(chunk=><section key={chunk.id} className="sxChunk" aria-label={chunk.section}>
 <h3>{chunk.section}<small>{chunk.location}</small></h3>
 <p className="sxChunkContent">{chunk.content}</p>
 {chunk.relatedIds.length>0&&<p className="sxRelated">关联条款：{chunk.relatedIds.map(id=>sectionNames.get(id)??id).join('；')}</p>}
 </section>)}</div>}
 <h3><BookOpen/>条款出处</h3>
 <a href={a.sourceUrl} target="_blank" rel="noreferrer">{a.publisher} · {a.title} · {a.version} <ArrowUpRight/></a>
 <small>发布机构：{a.publisher} · 适用范围：{a.scope}</small>
 <small>生效日期：{a.effectiveAt??'未标注'} · 失效日期：{a.expiresAt??'未标注'} · 核验日期：{a.verifiedAt??'未核验'}</small>
 <small>原文更新时间未标注 · 内容来自人工核验的官方资料快照，办理前请核对原文</small>
 {a.versions.length>0&&<><h3>版本记录</h3><div className="sxVersions">{a.versions.map(item=><button key={item.id} type="button" aria-pressed={item.version===a.version} onClick={()=>selectVersion(item.version)}>{item.version}{!item.available?'（不可用）':''}</button>)}</div></>}
 {related.length>0&&<><h3>继续了解</h3>{related.map(item=><button key={item.id} type="button" onClick={()=>openItem(item.id)}>{item.title} <ArrowUpRight/></button>)}</>}
 </>}
 </article></div>}
 </div></div>
}
export function Knowledge(){
 return isFormalRuntime()?<FormalKnowledge/>:<OfflineKnowledge/>
}
