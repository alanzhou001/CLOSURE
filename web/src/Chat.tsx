import {useEffect,useRef,useState} from 'react'
import type {ChangeEvent} from 'react'
import {ArrowUp,FileText,MessageCircle,Paperclip,Plus,Square,X} from 'lucide-react'
import type {Command,ConversationAttachment as Attachment,ConversationHistory as History,View} from './contract.generated'
import {explain,RequestError} from './api'
import {date,label,short} from './model'
import {ActionForm,Button,Entry,ErrorNotice,Field,Info,Section,number,useApp,type AppContext} from './ui'
import {allowance, price, Receipt, useGateway} from './Connections'
import {Launch} from './Intakes'
import {useChatProjects} from './ChatProjects'
import './chat.css'

type Thread=View<'conversations'>
type Person=View<'identities'>
type Item=History['items'][number]
const active=(message?:Item)=>message&&['queued','running'].includes(message.state)
const stamp=(thread:Thread)=>date(thread.data.created_at)+' · '+thread.data.turn_count+' 轮'+
  (thread.data.has_draft?' · 有未发送草稿':'')+(thread.data.handoff_turn_id?' · 已转委托草稿':'')

function enter(app:AppContext,person:Person,threadId:string){
  // The fragment contains opaque IDs only. No private body, file or receipt ever enters web storage.
  const path='#chat/'+person.id+'/'+threadId
  if(location.hash!==path)window.history.replaceState(null,'',path)
  app.open('与'+app.model.name('identities',person.id)+'对话',<Conversation key={threadId} id={threadId} personId={person.id}/>,true)
}

export function ResumeChat(){
  const app=useApp()
  const restored=useRef(false)
  useEffect(()=>{
    if(restored.current||app.session.state!=='ready')return
    restored.current=true
    const match=/^#chat\/([a-f0-9-]{36})\/([a-f0-9-]{36})$/.exec(location.hash)
    if(!match)return
    const person=app.model.find('identities',match[1])
    const thread=app.model.find('conversations',match[2])
    if(person&&thread&&thread.data.identity_id===person.id)enter(app,person,thread.id)
    else{app.close();app.notify('会话不存在或身份不匹配。',true)}
  },[app])
  return null
}

function Lobby({person,spaceId}:{person:Person,spaceId:string|null}){
  const app=useApp()
  const threads=app.model.all('conversations').filter(t=>t.data.identity_id===person.id&&t.data.space_id===spaceId).reverse()
  const [calls,setCalls]=useState(5)
  const perRequest=Math.max(...[person.data.primary_id,person.data.backup_id].map(key=>app.model.find('connections',key)?.data.ceiling_micro_usd??5000))
  return <ActionForm submit="新建对话" build={f=>({type:'conversation.open',expected_version:null,payload:{
      identity_id:person.id,space_id:spaceId,max_calls:number(f,'calls'),max_micro_usd:number(f,'calls')*perRequest,
    }})} onDone={res=>enter(app,person,res.resource.id)}>
    <div className="contact-intro"><span className={'portrait'+(person.data.coordinator?' chief':'')}>{Array.from(person.data.name)[0]}</span>
      <div><h3>{app.model.name('identities',person.id)} · {person.data.coordinator?'总协调者':'指定成员'}</h3>
        <small>{spaceId?app.model.name('spaces',spaceId)+' · ':''}{person.data.role}</small></div></div>
    {threads.length>0&&<div className="thread-list"><h3>继续对话</h3>
      {threads.map(t=><Entry key={t.id} item={t} heading={stamp(t)} note={short(t.id)}
        onClick={()=>enter(app,person,t.id)}/>)}</div>}
    <Field name="新对话次数上限" hint="仍受连接和账户剩余额度约束。可以先留一份本地草稿。">
      <input name="calls" type="number" required min={1} max={12} value={calls||''} onChange={e=>setCalls(Number(e.target.value))}/>
    </Field>
    <p className="muted">私聊最多占用 {price(calls*perRequest)}。点击「请求回复」才发送对话。新对话不带入其他私聊或项目材料。
      {person.data.coordinator&&!spaceId?'拟案单独预览与确认，受模型连接和账户额度限制。':''}</p>
  </ActionForm>
}

export function Talk({person,spaceId=null,compact=false,disabled=false}:{person?:Person,spaceId?:string|null,compact?:boolean,disabled?:boolean}){
  const {open,model}=useApp()
  const text=spaceId?'交给空间负责人':person?.data.coordinator?'与总协调者对话':'与'+model.name('identities',person?.id)+'对话'
  return <Button disabled={disabled||!person} aria-label={text} tone={person?.data.coordinator?'soft':''}
    className={compact?'talk-compact':''} onClick={()=>person&&open(text,<Lobby person={person} spaceId={spaceId}/>)}>
    <MessageCircle/>{compact&&!person?.data.coordinator?'对话':text}
  </Button>
}

export function ContinueChat({thread}:{thread:Thread}){
  const app=useApp()
  const p=app.model.find('identities',thread.data.identity_id)
  return <Button disabled={!p} onClick={()=>p&&enter(app,p,thread.id)}><MessageCircle/>继续对话</Button>
}

export function RecentChats(){
  const app=useApp()
  const rows=[...app.model.all('conversations')].reverse()
  if(!rows.length)return null
  return <Section title="最近对话" compact>
    {rows.slice(0,6).map(t=>{
      const p=app.model.find('identities',t.data.identity_id)
      const scope=t.data.space_id?app.model.name('spaces',t.data.space_id):'私聊'
      return <Entry key={t.id} item={t} heading={(p?app.model.name('identities',p.id):'未知身份')+' · '+scope}
        note={stamp(t)+' · '+short(t.id)} onClick={()=>p&&enter(app,p,t.id)}/>
    })}
  </Section>
}

function FileCard({file,remove}:{file:Attachment,remove?:()=>void}){
  return <div className="file-card">
    <FileText/><details><summary>{file.name} · {new TextEncoder().encode(file.text).length} B</summary>
      <pre>{file.text}</pre><small className="mono">SHA-256 · {file.sha256}</small></details>
    {remove&&<Button tone="icon" aria-label="移除文件" onClick={remove}><X/></Button>}
  </div>
}

export async function attachment(file:File,limit:2048|8192=2048):Promise<Attachment>{
  if(file.size>limit||file.size===0||!/[.](txt|md|csv)$/i.test(file.name)||file.name.length>100)
    throw Error(`请选择 1 至 ${limit.toLocaleString('en-US')} 字节的 TXT、Markdown 或 CSV 文件。`)
  const data=await file.arrayBuffer()
  const text=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(data)
  if(!text.trim()||text.includes(String.fromCharCode(0)))throw Error('文件需包含有效的 UTF-8 文本。')
  const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',data))
  const sha256=Array.from(digest,b=>b.toString(16).padStart(2,'0')).join('')
  return {text,sha256,name:file.name}
}

function Exchange({item,person,onPlan,canStart}:{item:Item,person:Person,onPlan?:(turn:Item)=>void,canStart?:boolean}){
  const {model}=useApp()
  const turn=model.find('turns',item.turn_id)
  const result=item.state==='unknown'?'未收到完整回执，已保留额度，不会重试。':
    item.state==='cancelled'?'已中止。部分回复不会进入后续上下文。':
    turn?.data.reason==='OUTPUT_LIMIT'?'达到本轮输出上限，已保留用量。请缩小问题范围。':
    turn?.data.reason==='CONTENT_FILTER'?'提供商未返回可用的完整回复。':
    item.state==='failed'?'调用失败，请核对本轮回执。':active(item)?'正在等待回复…':''
  return <article aria-label={'第 '+item.sequence+' 轮'} className="exchange">
    <div className="bubble mine"><small>我 · 第 {item.sequence} 轮</small>
      <div className="body-text">{item.text}</div>
      {item.attachment&&<FileCard file={item.attachment}/>}
      {onPlan&&item.state==='completed'&&<Button tone="quiet" className="quote-turn" disabled={!canStart} onClick={()=>onPlan(item)}>
        用这条消息拟案</Button>}
    </div>
    <div className="bubble theirs">
      <small>{model.name('identities',person.id)} · {model.name('connections',item.connection_id)} · {label(item.state)}</small>
      <div className="body-text" data-answer={item.state}>{item.answer??item.partial??result}</div>
      {turn&&<details><summary>本轮回执</summary><Receipt turn={turn}/></details>}
    </div>
  </article>
}

function Conversation({id,personId}:{id:string,personId:string}){
  const app=useApp()
  const {workspace,session,model}=app
  const thread=model.find('conversations',id)
  const person=model.find('identities',personId)
  const {gate,directory,error:gateError,loading}=useGateway()
  const [history,setHistory]=useState<History>()
  const [text,setText]=useState('')
  const [file,setFile]=useState<Attachment|null>(null)
  const [override,setOverride]=useState('')
  const [intent,setIntent]=useState<string>()
  const [refresh,setRefresh]=useState(0)
  const [error,setError]=useState('')
  const [readError,setReadError]=useState('')
  const [status,setStatus]=useState('')
  const [busy,setBusy]=useState(false)
  const [uncertain,setUncertain]=useState(false)
  const locked=useRef(false)
  const hydrated=useRef(false)
  const input=useRef<HTMLInputElement>(null)
  const desk=useRef<HTMLDivElement>(null)
  const feed=useRef<HTMLDivElement>(null)
  const pinned=useRef(true)
  const turns=model.all('turns').filter(t=>t.data.conversation_id===id)
  const change=turns.map(t=>t.id+t.version).join(',')
  const version=thread?.version
  const last=history?.items.at(-1)
  const pending=active(last)
  const success=history?.items.filter(i=>i.state==='completed')??[]
  const source=success.at(-1)
  const paired=session.state==='ready'
  useEffect(()=>{
    const dialog=desk.current?.closest('dialog')
    if(!dialog)return
    // CSS zoom and a phone's on-screen keyboard both change the usable dialog area.
    const measure=()=>{
      const zoom=dialog.currentCSSZoom||1
      const width=(window.visualViewport?.width??innerWidth)/zoom
      const height=(window.visualViewport?.height??innerHeight)/zoom
      dialog.style.setProperty('--chat-w',Math.floor(width*.96)+'px')
      dialog.style.setProperty('--chat-h',Math.floor(height*.9)+'px')
      dialog.classList.toggle('chat-short',height<=565)
    }
    const observer=new ResizeObserver(measure)
    observer.observe(dialog)
    observer.observe(document.documentElement)
    measure()
    window.visualViewport?.addEventListener('resize',measure)
    window.addEventListener('resize',measure)
    return ()=>{
      observer.disconnect()
      window.visualViewport?.removeEventListener('resize',measure)
      window.removeEventListener('resize',measure)
      dialog.style.removeProperty('--chat-w');dialog.style.removeProperty('--chat-h')
      dialog.classList.remove('chat-short')
    }
  },[])
  useEffect(()=>{
    if(!paired||!version)return
    const controller=new AbortController()
    let timer:number|undefined
    async function fetchCurrent(){
      try{
        const current=await workspace.api.conversation(personId,id,controller.signal)
        if(controller.signal.aborted)return
        setHistory(current);setReadError('')
        if(!hydrated.current){
          hydrated.current=true
          if(current.draft){setText(current.draft.text);setFile(current.draft.attachment)}
        }
        if(active(current.items.at(-1)))timer=window.setTimeout(fetchCurrent,130)
      }catch(e){
        if(controller.signal.aborted)return
        setReadError(explain(e))
        if(!(e instanceof RequestError&&e.status))timer=window.setTimeout(fetchCurrent,1500)
      }
    }
    void fetchCurrent()
    return ()=>{controller.abort();window.clearTimeout(timer)}
  },[paired,workspace,version,personId,id,change,refresh])
  useEffect(()=>{
    const log=feed.current
    if(!log)return
    pinned.current=true
    const stick=()=>{if(pinned.current)log.scrollTop=log.scrollHeight}
    stick()
    const resize=new ResizeObserver(stick)
    resize.observe(log)
    if(log.lastElementChild)resize.observe(log.lastElementChild)
    return ()=>resize.disconnect()
  },[last?.turn_id])
  useEffect(()=>{
    const log=feed.current
    if(log&&pinned.current)log.scrollTop=log.scrollHeight
  },[last?.state,last?.partial])
  const planner=useChatProjects({thread,person,history,text,file,consume:()=>{
    if(!history?.draft&&!busy){setText('');setFile(null);setStatus('')}
  },canStart:!!history&&!busy&&paired&&!readError&&
    history.version===version&&!pending&&!uncertain&&!model.control?.data.paused})
  useEffect(()=>{
    const log=feed.current
    if(log&&pinned.current)log.scrollTop=log.scrollHeight
  },[planner.latest])
  if(!thread||!person||thread.data.identity_id!==personId)return <ErrorNotice error="身份与会话不匹配。"/>
  const ids={identity_id:personId,conversation_id:id}
  const route=override||person.data.primary_id
  const connection=model.find('connections',route)
  const choices=[person.data.primary_id,person.data.backup_id].map(key=>model.find('connections',key))
  const credit=connection&&allowance(model,connection,gate,directory)
  const ceiling=connection?.data.ceiling_micro_usd??5000
  const sent=turns.filter(t=>t.data.dispatched)
  const used=sent.length
  const spent=sent.reduce((sum,t)=>sum+t.data.ceiling_micro_usd,0)
  const threadLeft=Math.max(0,Math.min(thread.data.max_calls-used,Math.floor((thread.data.max_micro_usd-spent)/ceiling)))
  const remaining=Math.min(threadLeft,credit?.remaining??0)
  const isContact=!thread.data.space_id||model.find('spaces',thread.data.space_id)?.data.contact_id===person.id
  const canEdit=!!history&&!busy&&paired&&!readError&&history.version===version
  const canAct=canEdit&&!pending&&!model.control?.data.paused&&isContact
  const ready=!!(gate||directory)&&!!connection?.data.verified&&credit?.available&&remaining>0&&choices.some(c=>c?.id===route)

  const choose=async(event:ChangeEvent<HTMLInputElement>)=>{
    const selected=event.target.files?.[0]
    event.target.value=''
    if(!selected)return
    setBusy(true);setError('');setStatus('')
    try{setFile(await attachment(selected))}
    catch(e){setFile(null);setError(explain(e))}
    finally{setBusy(false)}
  }

  const commit=async(command:Command)=>{
    if(locked.current)return
    locked.current=true;setBusy(true);setError('');setStatus('')
    try{
      await workspace.commit(command,crypto.randomUUID())
      if(command.type==='turn.request'){setText('');setFile(null);setOverride('')}
      if(command.type==='conversation.draft')setStatus('已保存未发送草稿，仅保留在本机。')
      if(command.type==='conversation.handoff'){setIntent(undefined);setStatus('已保存委托草稿，尚未建项。')}
    }catch(e){
      if(command.type==='turn.request'&&(!(e instanceof RequestError)||!e.status)){
        setUncertain(true)
      }
      setError(explain(e))
      await workspace.refresh()
    }finally{
      setRefresh(n=>n+1);locked.current=false;setBusy(false)
    }
  }
  const save=()=>history&&void commit({type:'conversation.draft',expected_version:history.version,payload:{...ids,text:text.trim(),attachment:file}})
  const request=()=>history&&connection&&void commit({type:'turn.request',expected_version:history.version,
    payload:{...ids,identity_version:person.version,connection_id:connection.id,connection_version:connection.version,
      text:text.trim(),attachment:file,ceiling_micro_usd:ceiling}})
  const handoff=history?.handoff&&{person:person.id,space:thread.data.space_id??undefined,goal:history.handoff.intent,
    source:{conversation_id:id,source_turn_id:history.handoff.source_turn_id,identity_id:person.id,prepared_at:history.handoff.prepared_at}}
  return <div className={planner.active?'chat-desk paired':'chat-desk'} ref={desk}>
    <div className="conversation">
    <div className="chat-bar">
      <span><span className="green">{thread.data.space_id?model.name('spaces',thread.data.space_id):'私聊'}</span> · {success.length} 轮有效上下文</span>
      <span>{planner.chief?'私聊':'本会话'}已占用 {used} / {thread.data.max_calls} 次</span>
    </div>
    <div ref={feed} onScroll={e=>{const log=e.currentTarget;pinned.current=log.scrollHeight-log.clientHeight-log.scrollTop<40}}
      className="transcript" role="log" aria-label="会话记录" aria-live="polite" aria-relevant="additions">
      {!history?<p>正在读取…</p>:history.items.length===0?<div className="chat-intro">
        <span className="portrait chief">{Array.from(person.data.name)[0]}</span>
        <h3>{app.model.name('identities',person.id)} · {person.data.role}</h3><p>{planner.chief?
          '可以先讨论，或写下需求后直接点「新建项目」「追加任务」。方案由你批准。':'可以先讨论目标，或引用一份本地文件。'}</p>
      </div>:history.items.map(item=><Exchange key={item.turn_id} item={item} person={person} onPlan={planner.fromTurn} canStart={planner.canStart}/>)}
      {planner.cards}
    </div>
    {planner.controls}
    {model.control?.data.paused&&<p role="status" className="notice warning">全局已暂停。仍可读取历史和中止回复。</p>}
    <ErrorNotice error={!paired?'离线中。恢复连接后只读取已有回执。':readError||error||gateError}/>
    {!isContact&&<ErrorNotice error="空间接收人已变更。历史可查，新讨论请返回空间发起。"/>}
    {status&&<p role="status" className="green">{status}</p>}
    {uncertain&&<div className="split"><span>本次提交状态待核对。不会自动重发。</span>
      <Button onClick={()=>{setText('');setFile(null);setUncertain(false);setError('');setRefresh(n=>n+1)}}>已核对记录，清空输入</Button></div>}
    {pending&&last?<div className="split"><small>关闭窗口后仍会继续。中止后已产生的费用保留占额。</small>
      <Button tone="danger" disabled={!canEdit} onClick={()=>void commit({type:'turn.cancel',expected_version:last.version,payload:{...ids,turn_id:last.turn_id}})}><Square/>中止回复</Button>
    </div>:<>
      {history?.handoff&&handoff&&<details><summary>委托草稿 · 仅本地</summary>
        <Info rows={[[ '来源轮次',history.items.find(i=>i.turn_id===history.handoff?.source_turn_id)?.sequence],['意图',history.handoff.intent],['保存时间',date(history.handoff.prepared_at)]]}/>
        {planner.chief&&planner.legacy?<Button onClick={()=>planner.legacy?.(handoff)}>继续编排委托</Button>:
          <Launch text="继续编排委托" initial={handoff}/>}
      </details>}
      {intent!==undefined&&source?<div className="stack">
        <Field name="委托意图" hint={'关联第 '+source.sequence+' 轮。只保存草稿，既不发给模型，也不创建或执行项目。'}>
          <textarea rows={3} maxLength={2048} value={intent} onChange={e=>setIntent(e.target.value)}/></Field>
        <div className="actions"><Button onClick={()=>setIntent(undefined)}>返回讨论</Button>
          <Button tone="primary" disabled={!canAct||!intent.trim()} onClick={()=>history&&void commit({
            type:'conversation.handoff',expected_version:history.version,payload:{...ids,source_turn_id:source.turn_id,intent:intent.trim()},
          })}>保存委托草稿</Button>
        </div>
      </div>:<>
        <div className="composer">
          <div className="chat-response" ref={planner.replySlot}/>
          {file&&<FileCard file={file} remove={()=>setFile(null)}/>}
          <textarea aria-label="输入对话内容" value={text} maxLength={2048} rows={3} disabled={!history||busy}
            placeholder="写下问题或补充说明…" onChange={e=>{setText(e.target.value);setStatus('')}}/>
          <div className="compose-tools">
            <input ref={input} hidden aria-label="本地文本文件" type="file" accept=".txt,.md,.csv" onChange={e=>void choose(e)}/>
            <Button tone="quiet" disabled={!history||busy} onClick={()=>input.current?.click()}><Paperclip/>引用文件</Button>
            <select value={route??''} aria-label="本轮模型连接" disabled={!person.data.primary_id||busy} onChange={e=>setOverride(e.target.value)}>
              {!person.data.primary_id&&<option value="">未配置连接</option>}
              {choices.map((c,i)=>c&&<option key={c.id} value={c.id} disabled={!c.data.enabled}>{i?'备用':'主'} · {c.data.alias}</option>)}
            </select>
            <Button tone="quiet" disabled={!canAct||!text.trim()||uncertain} onClick={save}>保存未发送</Button>
            <Button tone="primary" disabled={!canAct||!text.trim()||!ready||uncertain} onClick={request}><ArrowUp/>请求回复</Button>
          </div>
        </div>
        <div className="split">
          {loading?<small>正在核对额度…</small>:ready?<small>{connection?.data.provider} · {connection?.data.model} · 本轮最多 {price(ceiling)} · 剩余 {remaining} 次</small>
            :<small>{!gate&&!directory?'未获本机授权，可先存草稿。':!connection?.data.verified?'请在身份详情配置已验证的主备连接。':'额度不足或连接失效，请核对后继续。'}</small>}
          {source&&<Button tone="quiet" disabled={!canAct} onClick={()=>setIntent(history?.handoff?.intent??source.text)}><Plus/>转为委托</Button>}
        </div>
        {(gate||directory&&connection)&&<details><summary>{gate?.scope==='public-test'||directory?.testing?'仅限固定公开样例':'发送范围'} · 仅本会话成功历史和本次内容</summary>
          <p className="muted">发送到 {gate?.endpoint??connection?.data.endpoint}。{gate?.scope==='owner-chat'||directory?'包含本身份职责和':'不包含身份和职责，包含'}本轮文字、所选文件名及全文和上方成功问答中的同类内容。无工具、项目和其他会话访问权。每份附件最多 2,048 字节。</p>
        </details>}
      </>}
    </>}
    </div>
    {planner.content}
  </div>
}
