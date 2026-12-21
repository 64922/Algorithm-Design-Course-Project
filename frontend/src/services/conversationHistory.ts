import {useRef,useState} from 'react'
import {seeds,type Entry,type HistoryStatus} from '../History'
import type {Turn} from './demo'
import {parseCitationsSafe} from './citations'
import {
  SubmissionIdempotency,
  messageFingerprint,
  versionFingerprint,
} from './idempotency'
import {
  getConversationBranches,
  restoreTurnsFromBranchView,
  selectConversationBranch,
  submitConversationVersion,
  updateConversationFeedback,
  type BranchView,
  type VersionAction,
} from './branches'
import {
  ApiError,
  USER_MESSAGE_ROLE,
  conversationGroup,
  createConversation,
  deleteConversation,
  getConversation,
  getConversationMessages,
  listConversations,
  postConversationMessage,
  renameConversation,
  type Conversation,
  type ConversationMessage,
  type MessageSource,
  type MessageSubmission,
} from './conversations'

export type ConversationHistoryOptions={
  notify:(message:string)=>void
  rememberCurrent:()=>void
  onOpenRestored:(entry:Entry,turns:Turn[])=>void
}

export function restoreTurnsFromMessages(messages:ConversationMessage[]):Turn[]{
  const turns:Turn[]=[]
  for(const message of messages){
    if(message.role===USER_MESSAGE_ROLE){
      turns.push({q:message.content,a:'',steps:[],pendingReply:true})
      continue
    }
    if(message.role==='assistant'){
      const previous=turns.at(-1)
      const status=message.status==='CANCELLED'?{stopped:true}:
        message.status==='FAILED'?{error:{title:'上次回复未完成',message:'上次生成因超时或服务异常中断，可重试。'}}:{}
      const citations=parseCitationsSafe(message.citations)
      if(previous){
        previous.a=message.content
        previous.pendingReply=false
        if(citations.length)previous.citations=citations
        Object.assign(previous,status)
      }else{
        turns.push({q:'',a:message.content,steps:[],...(citations.length?{citations}:{}),...status})
      }
    }
  }
  return turns
}

export function useConversationHistory(
  formal:boolean,
  sequence:{current:number},
  options:ConversationHistoryOptions,
){
  const {notify,rememberCurrent,onOpenRestored}=options
  const [hist,setHist]=useState<Entry[]>(formal?[]:seeds)
  const [histStatus,setHistStatus]=useState<HistoryStatus|undefined>(
    formal?{text:'正在加载会话…'}:undefined,
  )
  const [searchHits,setSearchHits]=useState<Conversation[]|null>(null)
  const serverKeys=useRef(new Map<string,number>())
  const entryServers=useRef(new Map<number,string>())
  const historyToken=useRef(0)
  const searchToken=useRef(0)
  const openToken=useRef(0)
  const submissionKeys=useRef(new SubmissionIdempotency())
  const errorText=(error:unknown)=>
    error instanceof Error&&error.message?error.message:'操作失败，请稍后重试'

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
    return {
      key,
      title:conversation.title??'新对话',
      group:conversationGroup(conversation.updatedAt),
      q:'',
      serverId:conversation.id,
      updatedAt:conversation.updatedAt,
    }
  }

  function sortEntries(entries:Entry[]){
    return formal
      ? [...entries].sort((a,b)=>(b.updatedAt??'').localeCompare(a.updatedAt??''))
      : entries
  }

  function applyServerConversation(key:number,conversation:Conversation){
    serverKeys.current.set(conversation.id,key)
    entryServers.current.set(key,conversation.id)
    setHist(old=>sortEntries(old.map(entry=>entry.key===key?{
      ...entry,
      serverId:conversation.id,
      title:conversation.title??'新对话',
      group:conversationGroup(conversation.updatedAt),
      updatedAt:conversation.updatedAt,
    }:entry)))
  }

  function removeEntry(key:number){
    const serverId=entryServers.current.get(key)
    entryServers.current.delete(key)
    if(serverId&&serverKeys.current.get(serverId)===key)serverKeys.current.delete(serverId)
    setHist(old=>old.filter(entry=>entry.key!==key))
  }

  async function loadHistory(){
    if(!formal)return
    const token=++historyToken.current
    setHistStatus({text:'正在加载会话…'})
    try{
      const items=await listConversations()
      if(token!==historyToken.current)return
      const entries=items.map(serverEntry)
      setHist(sortEntries(entries))
      setHistStatus(entries.length?undefined:{text:'还没有会话，发送第一条消息开始记录。'})
    }catch(error){
      if(token!==historyToken.current)return
      setHistStatus({text:`加载会话失败：${errorText(error)}`,retry:()=>{void loadHistory()}})
    }
  }

  async function ensureServerId(key:number):Promise<string>{
    let serverId=entryServers.current.get(key)
    if(!serverId){
      const created=await createConversation()
      serverId=created.id
      applyServerConversation(key,created)
    }
    return serverId
  }

  function settleFailure(scope:string,fingerprint:string,error:unknown){
    if(
      error instanceof ApiError &&
      (error.status===409||error.status===404||error.status===422)
    )submissionKeys.current.settle(scope,fingerprint,'conflict')
  }

  async function submitMessage(
    key:number,
    content:string,
    source:MessageSource='text',
    canvas?:Record<string,unknown>|null,
    writeGuard?:boolean,
  ):Promise<MessageSubmission>{
    const scope=`message:${key}`
    const fingerprint=messageFingerprint(content,source)
    const clientMessageId=submissionKeys.current.keyFor(scope,fingerprint)
    try{
      const serverId=await ensureServerId(key)
      const submission=await postConversationMessage(serverId,{
        clientMessageId,
        content,
        source,
        canvas,
        writeGuard,
      })
      submissionKeys.current.settle(scope,fingerprint,'success')
      try{
        const conversation=await getConversation(serverId)
        applyServerConversation(key,conversation)
      }catch(error){
        notify(`会话更新失败：${errorText(error)}`)
      }
      return submission
    }catch(error){
      settleFailure(scope,fingerprint,error)
      throw error
    }
  }

  async function submitVersion(
    key:number,
    targetMessageId:string,
    input:{
      action:VersionAction
      content?:string
      source:MessageSource
      canvas?:Record<string,unknown>|null
    },
  ){
    const scope=`version:${key}`
    const fingerprint=versionFingerprint({
      targetMessageId,
      action:input.action,
      content:input.content,
      source:input.source,
    })
    const clientMessageId=submissionKeys.current.keyFor(scope,fingerprint)
    try{
      const serverId=await ensureServerId(key)
      const submission=await submitConversationVersion(serverId,targetMessageId,{
        clientMessageId,
        action:input.action,
        content:input.content,
        source:input.source,
        canvas:input.canvas,
      })
      submissionKeys.current.settle(scope,fingerprint,'success')
      try{
        const conversation=await getConversation(serverId)
        applyServerConversation(key,conversation)
      }catch(error){
        notify(`会话更新失败：${errorText(error)}`)
      }
      return submission
    }catch(error){
      settleFailure(scope,fingerprint,error)
      throw error
    }
  }

  async function loadMessages(key:number):Promise<ConversationMessage[]>{
    const serverId=entryServers.current.get(key)
    if(!serverId)return []
    return getConversationMessages(serverId)
  }

  async function loadBranchView(key:number):Promise<BranchView>{
    const serverId=entryServers.current.get(key)
    if(!serverId)return {items:[]}
    return getConversationBranches(serverId)
  }

  async function selectBranch(
    key:number,
    turnId:string,
    versionPosition:number,
    canvas?:Record<string,unknown>|null,
  ):Promise<BranchView>{
    const serverId=await ensureServerId(key)
    return selectConversationBranch(serverId,{turnId,versionPosition,canvas})
  }

  async function saveFeedback(
    key:number,
    messageId:string,
    value:'UP'|'DOWN'|null,
  ):Promise<ConversationMessage>{
    const serverId=entryServers.current.get(key)
    if(!serverId)throw new ApiError('会话不存在或已被删除',404,'NOT_FOUND',false)
    return updateConversationFeedback(serverId,messageId,value)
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
      notify(`搜索会话失败：${errorText(error)}`)
    }
  }

  async function openServerConversation(entry:Entry){
    const serverId=entry.serverId??entryServers.current.get(entry.key)
    if(!serverId){notify('会话不存在或已被删除');return}
    const token=++openToken.current
    rememberCurrent()
    try{
      const view=await getConversationBranches(serverId)
      if(token!==openToken.current)return
      const restored=restoreTurnsFromBranchView(view)
      onOpenRestored(entry,restored)
      setHist(old=>old.some(item=>item.key===entry.key)?old:sortEntries([entry,...old]))
    }catch(error){
      if(token!==openToken.current)return
      notify(`打开会话失败：${errorText(error)}`)
      if(error instanceof ApiError&&error.status===404)await loadHistory()
    }
  }

  function serverIdFor(entry:Entry):string|undefined{
    return entry.serverId??entryServers.current.get(entry.key)
  }

  function registerServerConversation(key:number,conversation:Conversation){
    serverKeys.current.set(conversation.id,key)
    entryServers.current.set(key,conversation.id)
  }

  function entryForSearch(item:Conversation):Entry{
    const existing=hist.find(entry=>entry.serverId===item.id)
    return existing?{
      ...existing,
      title:item.title??existing.title,
      group:conversationGroup(item.updatedAt),
      updatedAt:item.updatedAt,
    }:serverEntry(item)
  }

  async function deleteServerEntry(
    entry:Entry,
    activeKey:number,
    onActiveDeleted:()=>void,
  ):Promise<boolean>{
    const serverId=serverIdFor(entry)
    if(!serverId)return false
    try{
      await deleteConversation(serverId)
      if(activeKey===entry.key)onActiveDeleted()
      removeEntry(entry.key)
      return true
    }catch(error){
      notify(`删除会话失败：${errorText(error)}`)
      if(error instanceof ApiError&&error.status===404){
        if(activeKey===entry.key)onActiveDeleted()
        removeEntry(entry.key)
        await loadHistory()
        return true
      }
      return false
    }
  }

  async function renameServerEntry(entry:Entry,title:string):Promise<boolean>{
    const serverId=serverIdFor(entry)
    if(!serverId)return false
    try{
      const updated=await renameConversation(serverId,title)
      applyServerConversation(entry.key,updated)
      return true
    }catch(error){
      notify(`重命名失败：${errorText(error)}`)
      if(error instanceof ApiError&&error.status===404){
        await loadHistory()
        return true
      }
      return false
    }
  }

  return {
    hist,
    setHist,
    histStatus,
    searchHits,
    setSearchHits,
    loadHistory,
    submitMessage,
    submitVersion,
    loadMessages,
    loadBranchView,
    selectBranch,
    saveFeedback,
    runSearch,
    openServerConversation,
    serverIdFor,
    registerServerConversation,
    entryForSearch,
    removeEntry,
    deleteServerEntry,
    renameServerEntry,
  }
}
