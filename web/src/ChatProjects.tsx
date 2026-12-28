import {useEffect,useRef,useState} from 'react'
import {ArrowLeft,ClipboardList,FilePlus2,ListPlus,MessageCircle} from 'lucide-react'
import type {ConversationAttachment,ConversationHistory,View} from './contract.generated'
import {Button,Field,useApp} from './ui'
import {short,label,title} from './model'
import {EditorPane} from './Intakes'
import type {Initial} from './PlanFields'
import {destination,projectTitle} from './ProjectTarget'
import './chat-projects.css'

type Panel={kind:'choose'|'start'|'existing',initial:Initial,fromInput?:boolean}
type Props={thread?:View<'conversations'>,person?:View<'identities'>,history?:ConversationHistory,
  canStart:boolean,text:string,file:ConversationAttachment|null,consume:()=>void}

import {stateNames} from "./WorkReceipt"

export function useChatProjects({thread,person,history,canStart,text,file,consume}:Props){
  const {model}=useApp()
  const chief=person?.data.coordinator&&thread&&thread.data.identity_id===person.id&&!thread.data.space_id
  const root=useRef<HTMLElement>(null)
  const toolbar=useRef<HTMLDivElement>(null)
  const replySlot=useRef<HTMLDivElement>(null)
  const restored=useRef(false)
  const [panel,setPanel]=useState<Panel>()
  const [visible,setVisible]=useState(false)
  const [serial,setSerial]=useState(0)
  const [activeId,setActiveId]=useState<string>()
  const [replacing,setReplacing]=useState<Panel>()
  const [notice,setNotice]=useState('')
  const records=model.all('intakes').filter(r=>thread&&r.data.source?.conversation_id===thread.id&&
    r.data.source.identity_id===person?.id).sort((a,b)=>b.data.updated_at.localeCompare(a.data.updated_at))
  const projects=model.all('projects').filter(p=>!!destination(model,p))
  const hasPanel=!!panel&&visible
  function remember(id?:string){
    if(!location.hash.startsWith('#chat/'))return
    // History contains an opaque selection only. All private content stays in the owner API.
    window.history.replaceState(id?{intake:id}:null,'',location.href)
  }
  function enter(next:Panel){
    setSerial(s=>s+1);setPanel(next);setVisible(true);setReplacing(undefined);setNotice('')
    setActiveId(next.initial.id);remember(next.initial.id)
  }
  function open(next:Panel){
    const current=root.current?.querySelector('form')
    if(current?.getAttribute('aria-busy')==='true'||current?.dataset.uncertain==='true'){
      setNotice('请先在当前方案中核对提交结果。');setVisible(true);return
    }
    if(current?.dataset.unsaved==='true'){
      setReplacing(next);setVisible(true);return
    }
    enter(next)
  }
  function hide(){
    setVisible(false);setReplacing(undefined);setNotice('');remember()
    requestAnimationFrame(()=>toolbar.current?.querySelector('button')?.focus())
  }
  useEffect(()=>{
    if(restored.current||!history||!thread)return
    restored.current=true
    const prior=records.find(r=>r.id===window.history.state?.intake)
    if(prior)enter({kind:'existing',initial:{id:prior.id}})
  },[history,thread])
  useEffect(()=>{
    if(!hasPanel||!root.current)return
    const node=root.current
    const dialog=node.closest('dialog')
    node.scrollTop=0
    dialog?.scrollTo({top:0})
    node.focus({preventScroll:true})
  },[hasPanel,serial,replacing,notice])
  if(!thread||!person||thread.data.space_id||(!chief&&!records.length))return {active:false,chief:false}
  function fresh(useComposer=true):Initial{
    const supplied=useComposer&&!!(text.trim()||file)
    return {person:person!.id,goal:supplied?text.trim():'',material:supplied?file:null,
      source:{identity_id:person!.id,conversation_id:thread!.id,source_turn_id:null,
        prepared_at:null,thread_version:thread!.version}}
  }
  function append(id:string){
    const p=projects.find(x=>x.id===id)
    const target=p&&destination(model,p)
    if(!p||!target){open({kind:'choose',initial:fresh(false)});return}
    open({kind:'start',fromInput:panel?.kind==='choose'&&panel.fromInput,initial:{...(panel?.kind==='choose'?panel.initial:fresh(false)),target,
      space:model.find('missions',p.data.mission_id)?.data.space_id,projectName:p.data.name}})
  }
  function resume(id:string){
    if(!records.some(r=>r.id===id))return
    if(id===activeId){show();return}
    open({kind:'existing',initial:{id}})
  }
  const legacy=(initial:Initial)=>{
    const existing=records.find(r=>r.data.source?.prepared_at===initial.source?.prepared_at&&
      r.data.source?.source_turn_id===initial.source?.source_turn_id)
    if(existing)resume(existing.id)
    else open({kind:'start',initial})
  }
  const fromTurn=chief?(item:ConversationHistory['items'][number])=>{
    if(!canStart)return
    const initial=fresh(false)
    open({kind:'start',initial:{...initial,goal:item.text,source:{...initial.source!,source_turn_id:item.turn_id}}})
  }:undefined
  const newPlan=()=>open({kind:'start',initial:fresh(),fromInput:true})
  const choose=()=>open({kind:'choose',initial:fresh(),fromInput:true})
  const show=()=>{setVisible(true);remember(activeId);setReplacing(undefined);setNotice('')}
  const controls=<div className="chat-intents" ref={toolbar} role="group" aria-label="会话中的项目">
    {panel&&!visible&&<Button tone="soft" onClick={show}>
      <ClipboardList/>继续当前方案</Button>}
    {chief&&<>
      <Button tone="soft" disabled={!canStart} onClick={newPlan}><FilePlus2/>新建项目</Button>
      <Button disabled={!canStart||!projects.length} title={projects.length?'选择项目后拟案':'暂无可追加的活动项目'}
        onClick={choose}><ListPlus/>追加任务</Button>
    </>}
    {records.length>0&&<select aria-label="本次私聊的委托" value="" onChange={e=>resume(e.target.value)}>
      <option value="" disabled>委托记录 · {records.length}</option>
      {records.map(r=><option key={r.id} value={r.id}>
        {r.data.target_id?'追加':'建项'} · {title(r)} · {r.data.state==='applied'?'已批准':label(r.data.state)} · {short(r.id)}
      </option>)}
    </select>}
  </div>
  const selected=panel?.initial
  const previous=records.find(r=>r.id===activeId)
  const adding=!!selected?.target||!!previous?.data.target_id||panel?.kind==='choose'
  const cards=records.length>0&&<div className="chat-projects" aria-label="最近的委托">
    <small>最近的委托 · 拟案单独计入模型连接与账户额度</small>
    {records.slice(0,2).reverse().map(r=>{
      const batch=model.all('applications').find(a=>a.data.intake_id===r.id)
      const passed=batch?.data.task_ids.filter(id=>{
        const t=model.find('tasks',id)
        return t?.data.state==='succeeded'&&!t.data.stale
      }).length
      return <button key={r.id} type="button" className="chat-project" onClick={()=>resume(r.id)}>
        <ClipboardList/><span><b>{r.data.target_id?'追加任务':'新建项目'} · {r.data.display_name||'待命名'}</b>
        <small>{batch?.data.delivery_state?stateNames[batch.data.delivery_state]:batch?'已批准 · 本批验收 '+passed+' / '+batch.data.task_ids.length:
          label(r.data.state)+' · 修订 '+r.data.revision} · {short(r.id)}</small></span>
      </button>
    })}
  </div>
  const content=panel&&selected&&<section tabIndex={-1} className="chat-plan" ref={root} hidden={!visible}
      aria-label="私聊中的委托">
    <div className="chat-plan-head">
      <div><small>总协调者 · {model.name('identities',person.id)}</small>
        <h2>{adding?'追加任务':'新建项目'}{previous?.data.display_name?' · '+previous.data.display_name:''}</h2>
      </div>
      <Button tone="quiet" data-modal-back onClick={hide}><MessageCircle/>返回私聊</Button>
    </div>
    {notice&&<p className="notice warning" role="alert">{notice}</p>}
    {replacing&&<div className="plan-callout" role="alert">
      <b>当前方案有未保存的修改</b>
      <div className="actions"><Button onClick={()=>setReplacing(undefined)}>保留当前编辑</Button>
        <Button tone="danger" onClick={()=>enter(replacing)}>放弃未保存修改</Button></div>
    </div>}
    {panel.kind==='choose'?<div className="choose-project">
      <h3>选择要追加任务的项目</h3>
      <p>核对空间、项目编号与任务图版本。你可以在这里指定前置任务并审核新增范围。</p>
      <Field name="目标项目"><select aria-label="目标项目" value="" onChange={e=>append(e.target.value)}>
        <option value="" disabled>请选择已有项目</option>
        {projects.map(p=><option key={p.id} value={p.id}>{projectTitle(model,p)}</option>)}
      </select></Field>
      {!projects.length&&<small>没有可追加的项目，请先确认项目、目标和空间均已启用。</small>}
      <Button onClick={hide}><ArrowLeft/>暂不追加</Button>
    </div>:<EditorPane key={serial} initial={selected}
      chat={{history,visible,done:hide,append,
        reply:chief&&canStart&&!file&&!replacing&&replySlot.current?
          {slot:replySlot.current,text:text.trim(),take:()=>{show();consume()}}:undefined,
        saved:(id,draft)=>{
        if(panel.fromInput&&!activeId&&selected.goal===text.trim()&&selected.material===file&&
          draft.goal===selected.goal&&draft.material?.sha256===file?.sha256)consume()
        setActiveId(id)
        if(root.current&&!root.current.hidden)remember(id)
      }}}/>}
  </section>
  return {active:hasPanel,chief:!!chief,controls,content,legacy,fromTurn,canStart,cards,replySlot,latest:records[0]?.data.updated_at}
}
