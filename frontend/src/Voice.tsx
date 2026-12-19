import {useEffect,useState} from 'react'
import {Check,X} from 'lucide-react'
export function Voice({finish}:{finish:(accept:boolean)=>void}){
  const [elapsed,setElapsed]=useState(0)
  useEffect(()=>{
    const timer=setInterval(()=>setElapsed(v=>v+1),1000)
    return ()=>clearInterval(timer)
  },[])
  return <div className="voice">
    <span>模拟听写　{[Math.floor(elapsed/60),elapsed%60].map(v=>String(v).padStart(2,'0')).join(':')}</span>
    <div aria-hidden className="wave">{Array.from({length:23},(_,i)=><i key={i} style={{height:10+(i*17)%27,animationDelay:-i*.13+'s'}}/>)}</div>
    <button aria-label="取消听写" onClick={()=>finish(false)}><X/></button>
    <button aria-label="填入示例转写" className="send" onClick={()=>finish(true)}><Check/></button>
  </div>
}
