import {useState} from 'react'
import {Activity,Braces,Database,FlaskConical,ArrowRight,Play,Network} from 'lucide-react'
import {routes} from '../services/routes'
import {articles,matches} from './Knowledge'
import type {Turn} from '../services/demo'

const samples=['周六从武汉到上海，两个人，票价多少？','从南京到杭州，几点出发，坐多久？','第二趟几点到？']
const tabs=['NLP 解析','对话追踪','检索分析','模型评估']
const icons=[Braces,Network,Database,FlaskConical]
function parse(q:string){
 const cities=routes.flatMap(r=>[r.from,r.to]).join('|')
 const tokens=[...q.matchAll(new RegExp(cities+'|周[一二三四五六日]|明天|今天|[一二两三四五1-5]个?人|第[一二三]趟','g'))]
 let city=0
 const slots=tokens.map(m=>({index:[...q.slice(0,m.index)].length,value:m[0],name:m[0].endsWith('人')?'乘车人数':m[0].startsWith('第')?'候选指代':cities.includes(m[0])?(city++?'到达城市':'出发城市'):'出发日期'}))
 const intents=[slots.some(s=>s.name!=='候选指代')&&'INFORM_CONSTRAINT',/价格|票价|多少钱/.test(q)&&'REQUEST_PRICE',/几点到/.test(q)&&'REQUEST_ARRIVAL_TIME',/多久|时长/.test(q)&&'REQUEST_DURATION',/几点出发/.test(q)&&'REQUEST_DEPARTURE_TIME',/查车|车次/.test(q)&&'REQUEST_TRAIN'].filter(Boolean)
 return {slots,intents}
}
const tasks=[
 ['NLU','解析需求','识别武汉、上海、周六与人数，记录票价查询。'],
 ['DST','更新状态','依赖解析结果 · 出发城市与到达城市写入当前焦点。'],
 ['DAG','编排任务','依赖状态更新 · 核对日期，查询车次，汇总报价。'],
 ['TOOL','执行工具','依赖任务编排 · 查询模拟车次与价格，等待查询完成。'],
 ['LLM','组织回答','依赖工具结果 · 汇总铁路费用和车次依据。'],
 ['STATE','保存结果','依赖回答完成 · 保存展示顺序及当前计划。']
]
const groups=[
 ['字符 TF-IDF + LR','MacBERT · 当前句','MacBERT · 上轮回复','MacBERT · 状态摘要'],
 ['BM25','BGE 向量','RRF 融合','BGE 重排'],
 ['完整枚举','逐段贪心','约束剪枝 DFS']
]
export function Lab({last}:{last?:Turn}){
 const [tab,go]=useState(0),[q,type]=useState(last?.q??samples[0]),[text,run]=useState(q)
 const [step,select]=useState(0),[group,set]=useState(0)
 const {slots,intents}=parse(text),hits=matches(text)
 const trace=last?.steps.length?last.steps.map((s,i)=>['0'+(i+1),s,'本轮原型步骤 · 未采集工具依赖与耗时']):tasks
 return <div className="sx scroll"><div className="sxWrap">
 <div className="sxLab"><div><small><Activity/>　RAILMIND　 /　 NLP</small><h2>算法实验室</h2><p>解析语言、追踪任务，查看证据如何影响回答。</p></div>
 <svg viewBox="0 0 360 118" aria-hidden>{[0,1,2,3,4].map(i=>[0,1,2].map(j=><path key={i+'-'+j} d={'M10 '+(15+i*22)+' C100 '+(15+i*22)+' 90 '+(25+j*34)+' 174 '+(25+j*34)+' S255 59 340 59'} stroke="#81cfff" opacity=".35" fill="none"/>))}
 {[5,3,1].map((n,i)=>Array.from({length:n},(_,j)=><circle key={i+'-'+j} cx={10+i*165} cy={59+(j-(n-1)/2)*(i?34:22)} r="6" fill="#8ce3ff" stroke="#e3fcff"/>))}</svg></div>
 <div className="sxTabs">{tabs.map((t,i)=>{const Icon=icons[i];return <button key={i} aria-pressed={tab===i} onClick={()=>{go(i);const v=i===2?'开车后还能退票吗？':last?.q??samples[0];type(v);run(v);select(0)}}><Icon/>{t}</button>})}</div>
 {(tab===0||tab===2)&&<section className="sxBox"><form className="sxLine" onSubmit={e=>{e.preventDefault();run(q.trim())}}><input aria-label="测试文本" value={q} onChange={e=>type(e.target.value)}/><button className="sxBlue" disabled={!q.trim()}><Play/>{tab?'检索':'解析'}</button></form>
 <div className="sxExamples">{(tab?['如何改签？','学生优惠票','宠物托运']:samples).map(v=><button key={v} onClick={()=>{type(v);run(v)}}>{v}</button>)}</div></section>}
 {tab===0&&<div className="sxPair"><section className="sxBox"><h3>实体标注 <small>本地规则演示</small></h3>
 <div className="sxMarked">{[...text].map((v,i)=>{const s=slots.findIndex(x=>i>=x.index&&i<x.index+x.value.length);return s<0?v:<mark key={i} data-c={s%3}>{v}</mark>})}</div>
 <h3>意图集合</h3>{intents.length?intents.map(v=><code key={String(v)}>{v}</code>):'未命中示例规则'}<p>未调用训练模型，不提供预测置信度。</p></section>
 <div className="sxBox"><h3>槽位与区间 <small>左闭右开</small></h3>{slots.map((s,i)=><div className="sxRow" key={i}><span>{s.name}</span><b>{s.value}</b><code>[{s.index}, {s.index+s.value.length})</code></div>)}{!slots.length&&'未识别到槽位'}</div></div>}
 {tab===1&&<div className="sxBox"><h3>{last?.steps.length?'最近一轮 · 原型进度':'标准执行路径 · 示例'}<small>耗时未知　Token 未采集</small></h3><p>{last?.steps.length?last.q:samples[0]}</p>
 <div className="sxFlow">{trace.map(([key,title],i)=><button key={i} aria-pressed={i===step} onClick={()=>select(i)}><small>{key}</small>{title}<ArrowRight/></button>)}</div>
 <blockquote>{trace[step]?.[2]}</blockquote><p>状态　{last?.stopped?'已停止':last?.steps.length?'未采集真实执行状态':'示例回放'} · 不展示模型内部推理</p></div>}
 {tab===2&&<section className="sxBox"><h3>候选证据 <small>按相邻双字命中数排序 · 未运行向量模型</small></h3>
 {hits.slice(0,5).map(({i,score},k)=><details key={i}><summary>0{k+1}　{articles[i][1]} <b>{score} 处匹配</b></summary><p>{articles[i][2]} · {articles[i][3]}</p></details>)}
 {!hits.length&&<p>缺少适用证据，应澄清或拒答。</p>}</section>}
 {tab===3&&<section className="sxBox"><h3>实验对照 <small>未导入实验结果</small></h3><div className="sxTabs">{['意图与槽位','知识检索','行程搜索'].map((v,i)=><button key={i} aria-pressed={group===i} onClick={()=>set(i)}>{v}</button>)}</div>
 <table><thead><tr>{['实验组',...['意图 Macro F1|集合准确率|实体 F1|延迟|样本数','Recall@5|MRR@5|条款全命中|P95|恰当拒答','可行率|总价|总耗时|搜索耗时|搜索节点'][group].split('|')].map(x=><th key={x}>{x}</th>)}</tr></thead>
 <tbody>{groups[group].map((v,i)=><tr key={v}><td><code>{'ERP'[group]}{i}</code>{v}</td>{[1,2,3,4,5].map(j=><td key={j}>—</td>)}</tr>)}</tbody></table><p>横线代表待实测。实验组用于离线对照，不切换对话执行路径。</p></section>}
 </div></div>
}
