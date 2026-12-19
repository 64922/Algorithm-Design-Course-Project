import {useState} from 'react'
import {BookOpen,ArrowUpRight,Search,Send,Bookmark,Library} from 'lucide-react'
import {source} from '../services/demo'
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
export function Knowledge(){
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
