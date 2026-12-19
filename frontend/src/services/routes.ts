// 固定的原型数据，不代表真实票价、经停站或运行时刻。
function clock(minutes:number){
  return [Math.floor(minutes/60),minutes%60].map(n=>String(n).padStart(2,'0')).join(':')
}
function duration(minutes:number){
  return (minutes>=60?Math.floor(minutes/60)+' 小时 ':'')+minutes%60+' 分'
}
function route(from:string,to:string,theme:string,stations:string[],prices:number[],times:number[],code:number){
  const options=['综合推荐','经济优先','时间优先'].map((name,i)=>{
    const start=[492,428,545][i]
    return {start,minutes:times[i],name,price:prices[i],depart:clock(start),arrive:clock(start+times[i]),
      duration:duration(times[i]),train:['G','D','G'][i]+(code+[0,104,206][i])}
  })
  const via=stations[Math.floor(stations.length/2)]
  return {from,to,theme,stations,options,via,back:{minutes:times[3],train:'G'+(code+105),arrive:clock(970+times[3]),duration:duration(times[3])},
    prompt:'周末两个人从'+from+'去'+to+'，途经'+via+'，帮我安排周六出发、周日返回的高铁行程。'}
}
export const routes=[
  route('武汉','上海','江城出发，周末看外滩',['武汉','合肥南','南京南','苏州','上海虹桥'],[336,281,369],[258,342,233,262],102),
  route('北京','西安','从故宫到古城墙',['北京西','石家庄','郑州东','洛阳龙门','西安北'],[515,452,568],[331,404,281,338],405),
  route('成都','重庆','一场川渝美食之旅',['成都东','资阳北','内江北','永川东','重庆西'],[154,115,168],[102,132,83,108],8501),
  route('广州','深圳','大湾区周末漫游',['广州南','虎门','光明城','深圳北'],[75,66,82],[45,57,35,46],6201),
  route('南京','杭州','江南山水与古城',['南京南','溧水','宜兴','湖州','杭州东'],[117,95,128],[85,111,69,87],7301),
  route('郑州','长沙','一路向南的烟火气',['郑州东','信阳东','武汉','岳阳东','长沙南'],[396,325,432],[246,291,209,250],501)
]
export type Route=typeof routes[number]
export function matchRoute(q:string){
  return routes.find(r=>q.includes(r.from)&&q.indexOf(r.to)>q.indexOf(r.from))
}
