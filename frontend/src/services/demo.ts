import type {Branch,Context} from './dialogue'
import type {KnowledgeCitation} from './citations'
import {routes,type Route} from './routes'
export const examples=[routes[0].prompt,'对比一下这三套方案','学生优惠票怎么买？']
export const source='https://mobile.12306.cn/otsmobile/h5/otsbussiness/studentInstruction/student-ticket-instruction.html'
export const clauses=[
 {title:'优惠乘车区间',quote:'家庭居住地和学校所在地不在同一城市时',note:'核对学生证上登记的区间与本次旅程是否相符。'},
 {title:'学生优惠资质核验',quote:'学生每学年乘车前应在线完成学生优惠资质核验',note:'也可携带相应证件到指定车站窗口或自助设备办理。'}
]
export type Turn={
 q:string,a:string,steps:string[],citation?:boolean,planning?:boolean,slow?:boolean,stopped?:boolean,
 failure?:number,before?:Context,versions?:(Branch|undefined)[],position?:number,
 vote?:number,elapsed?:number,finished?:number,pendingReply?:boolean,
 error?:{title:string;message:string},
 turnId?:string,userMessageId?:string,assistantMessageId?:string,runId?:string,canvas?:Context,
 citations?:KnowledgeCitation[],branchTarget?:string,branchAction?:'edit'|'regenerate'|'retry',branchContent?:string
}
export function answer(q:string,num:number,r:Route,hasPlan:boolean):Turn{
 if(/学生|毕业|核验|优惠区间/.test(q))return {q,a:'仅凭出发地和目的地还不能判断。建议你先核对两件事。\n\n**1. 乘车区间**　学校与家庭居住地需在不同城市。请把本次行程与学生证标注的优惠区间对照。[1](#ref1)\n\n**2. 优惠资质**　每学年乘车前需要完成核验，可在线或到车站办理。[2](#ref2)\n\n你学生证上登记的区间是哪两座城市？',steps:['检索学生票说明','核对适用条款'],citation:true}
 if(/退票|改签|预订|买票|订票/.test(q))return {q,a:'这里是交互原型，暂不办理交易。你可以在订单中心查看模拟车票，或继续比较行程。',steps:[]}
 if(!hasPlan)return {q,a:'',steps:[]}
 const {options}=r
 const a=/比较|对比|三套/.test(q)?'按 '+num+' 人往返计算，经济方案比综合方案少花 **¥'+(options[0].price-options[1].price)*2*num+'**，但单程用时更长。':''
 return {q,a,steps:['查询车次']}
}
