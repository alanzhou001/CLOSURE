
import {useEffect,useState} from 'react'
import {createPortal} from 'react-dom'
import {ArrowRight,Check,ChevronRight,ClipboardList,FilePlus2,RotateCcw,Send,Square} from 'lucide-react'
import type {ConversationHistory,IntakeDetail,View} from './contract.generated'
import {date,short,label,title,scopeLabels} from './model'
import {drifted} from './ProjectTarget'
import {Button,Field,Info,Section,Pill,ErrorNotice,useApp} from './ui'
import {price,Receipt} from './Connections'
import {Brief,Tasks,Document,methods,scopes,type Initial} from './PlanFields'
import {useIntake} from './useIntake'
import {ReadEvidence} from './evidence'
import './intakes.css'
import {Schedule,tools} from './WorkPolicy'
import {WorkReceipt,stateNames} from './WorkReceipt'

type Editor=ReturnType<typeof useIntake>
type Review=NonNullable<IntakeDetail['review']>
const changeNames:Record<string,string>={orchestration:'调度与执行范围',goal:'委托目标',space_name:'空间名称',space_id:'空间',receiver:'拟案方式',identity_id:'接收人',
  project_name:'项目名称',criteria:'验收标准',tasks:'任务',limit:'执行上限',reference:'知识版本',material:'来源材料',valid_until:'材料有效期',
  covers:'标准映射',key:'编号',text:'内容',objective:'任务内容',assignee_id:'执行人',method:'方法',depends_on:'依赖',clarification:'补充口径',target:'追加范围'}
function pathText(path:string){
  return path.slice(1).split('/').map(part=>/^\d+$/.test(part)?Number(part)+1:changeNames[part]??part).join(' · ')
}
function Changes({paths}:{paths:string[]}){
  return <div className="plan-options">{paths.length?paths.map(v=><code key={v} title={v}>{pathText(v)}</code>):<small>内容未变化</small>}</div>
}

export function Launch({initial={},text='新建委托',primary=false}:{initial?:Initial,text?:string,primary?:boolean}){
  const {open,model,session}=useApp()
  const existing=initial.id??(initial.source?model.all('intakes').find(i=>i.data.source?.conversation_id===initial.source?.conversation_id&&
    i.data.source?.prepared_at===initial.source?.prepared_at)?.id:undefined)
  return <Button tone={primary?'primary':''} disabled={session.state!=='ready'} onClick={()=>{
    if(location.hash.startsWith('#chat/'))window.history.replaceState(null,'',location.pathname+location.search)
    open(existing?'委托与方案':'新建委托',<EditorPane initial={{...initial,id:existing}}/>,true)
  }}>{existing?<ClipboardList/>:<FilePlus2/>}{text}</Button>
}
export function IntakeBoard({space}:{space?:string}){
  const {model,open}=useApp()
  const [all,setAll]=useState(false)
  const batches=new Map(model.all('applications').map(a=>[a.data.intake_id,a.data.delivery_state]))
  const state=(id:string)=>batches.get(id)
  const priority=(id:string,kind:string)=>state(id)==='submitted'?2:Number(kind==='review')
  const rows=[...model.all('intakes')].filter(r=>!space||r.data.space_id===space)
    .sort((a,b)=>priority(b.id,b.data.state)-priority(a.id,a.data.state)||b.data.updated_at.localeCompare(a.data.updated_at))
  if(!rows.length)return null
  return <Section title="委托与方案" className="intake-board" compact action={<>
    <small>{rows.filter(i=>i.data.state==='review').length} 份待审核 · {rows.filter(i=>state(i.id)==='submitted').length} 份待验收</small>
    {rows.length>5&&<Button tone="quiet" onClick={()=>setAll(!all)}>{all?'收起':'查看全部'}</Button>}</>}>
    {rows.slice(0,all?rows.length:5).map(r=><button type="button" className="entry intake-row" key={r.id}
      onClick={()=>open('委托与方案',<EditorPane initial={{id:r.id}}/>,true)}>
      <Pill state={r.data.state}>{state(r.id)?stateNames[state(r.id)!]:r.data.target_id&&r.data.state==='applied'?'已追加':label(r.data.state)}</Pill>
      <span className="entry-body"><strong>{title(r)}</strong>
        <small>{r.data.target_id?'追加 · '+short(r.data.target_id)+' · ':''}{r.data.identity_id?model.name('identities',r.data.identity_id):'手工拟案'} · 修订 {r.data.revision} · {date(r.data.updated_at)}</small></span>
      <ChevronRight/>
    </button>)}
  </Section>
}

function Candidates({rows}:{rows:Review['candidates']}){
  return <details className="plan-details"><summary>可选方法与排除原因</summary>
    {rows.map(x=><div className="candidate" key={x.name}><Pill state={x.eligible?'active':'stale'}>{x.eligible?'可用':'排除'}</Pill>
      <code>{x.name}</code><small>{x.reason}</small></div>)}</details>
}

function Archive({e}:{e:Editor}){
  const q=e.row
  if(!q)return null
  return <details className="plan-details"><summary>原始委托与修订记录 · {q.data.revision}</summary>
    <p className="body-text">{q.initial.goal||'初始目标待补充'}</p>
    {q.data.source&&<small>源会话 {short(q.data.source.conversation_id)} · {q.data.source.source_turn_id?'轮次 '+short(q.data.source.source_turn_id):'直接拟案'}</small>}
    {q.history.map(h=><div className="revision" key={h.revision}><small>修订 {h.revision} · {date(h.updated_at)} · {short(h.digest)}</small>
      <Changes paths={h.diff}/></div>)}
    {!!e.versions.length&&<Field name="查看历史方案"><select value={e.compare?.id??''} onChange={ev=>e.showPast(ev.target.value)}>
      <option value="">选择版本</option>
      {e.versions.map(p=><option value={p.id} key={p.id}>v{p.data.number} · {label(p.data.state)} · {short(p.data.digest)}</option>)}
    </select></Field>}
    {e.compare&&<div className="plan-callout"><b>只读 · v{e.compare.data.number}</b>
      {e.compare.comment&&<p>{e.compare.comment}</p>}<Document doc={e.compare.draft}/><Changes paths={e.compare.diff}/></div>}
  </details>
}

function PlanningBills({items}:{items:View<'turns'>[]}){
  if(!items.length)return null
  const charged=items.filter(t=>t.data.dispatched)
  return <details className="plan-details"><summary>规划账单 · {charged.length} 次 · 占用 {price(charged.reduce((n,t)=>n+t.data.ceiling_micro_usd,0))}</summary>
    {items.map((r,i)=><details key={r.id}><summary>第 {i+1} 次 · {label(r.data.state)} · {date(r.data.started_at)}</summary>
      <Receipt turn={r}/></details>)}</details>
}

function Quote({e}:{e:Editor}){
  const q=e.quote!
  const c=e.app.model.find('connections',q.connection_id)
  return <div className="plan-pane">
    <div className="plan-callout"><b>{e.person?.data.name} · {c?.data.alias} · {c?.data.model}</b>
      <small>{c?.data.endpoint}</small>
      <p>本次仅请求澄清或拟案，最多占用 {price(q.ceiling_micro_usd)}。失败、中止和超时也占额度。不会调用工具或自动切换模型。</p>
      <small>确认下方两条消息后才发送。未选中的会话、文件和其他项目不会一并发送。</small></div>
    <Candidates rows={q.candidates}/>
    {q.messages.map(m=><div key={m.role}><h3>{m.role==='system'?'规划规则':'本次发送的内容'}</h3>
      <pre className="plan-message">{m.content}</pre></div>)}
    <small>范围摘要 · {q.scope_digest}</small>
  </div>
}

function displayField(d:Review['draft'],path:string,e:Editor){
  if(path==='/target'&&d.target){
    const t=d.target
    return [short(t.project_id),'图 v'+t.graph_revision,t.executor_id?short(t.executor_id):'新建执行人',
      '前置 '+(t.after_task_ids.map(id=>short(id)).join('、')||'无'),
      '原目标 '+(t.mappings.map(r=>r.task_key+' → '+r.criterion_key).join('、')||'不变')].join(' · ')
  }
  let value:unknown=d
  for(const k of path.slice(1).split('/')){
    if(!value||typeof value!=='object')return '无'
    value=(value as Record<string,unknown>)[k]
  }
  if(value===null||value===undefined||value==='')return '无'
  if(Array.isArray(value))return value.map(r=>typeof r==='object'?r.key:r).join('、')||'无'
  if(typeof value==='object'){
    const record=value as Record<string,string>
    return record.sha256?[record.name,short(record.sha256)].join(' '):record.objective??record.text??'无'
  }
  if(path==='/receiver')return scopes[d.receiver]
  if(path==='/space_id')return e.app.model.name('spaces',String(value))
  if(path==='/identity_id'||path.endsWith('/assignee_id'))return e.app.model.name('identities',String(value))
  if(path==='/orchestration')return value?JSON.stringify(value):'本地工具'
  if(path.endsWith('/method'))return methods[String(value)]??tools[String(value)]??String(value)
  return String(value)
}
function Difference({e}:{e:Editor}){
  const p=e.review!
  const api=e.app.workspace.api
  const prev=e.versions.find(v=>v.data.number===p.data.number-1)
  const [before,setBefore]=useState<Review|null>()
  const [failed,setFailed]=useState(false)
  const id=e.row!.intake_id
  useEffect(()=>{
    if(!prev)return
    const abort=new AbortController()
    void api.intake(id,prev.id,abort.signal).then(q=>{
      if(!abort.signal.aborted)setBefore(q.review)
    }).catch(()=>{if(!abort.signal.aborted)setFailed(true)})
    return ()=>abort.abort()
  },[api,prev?.id,id])
  if(!p.diff.length||p.data.number<2)return null
  return <details className="plan-details" open><summary>与 v{p.data.number-1} 的差异</summary>
    {before&&before.id===prev?.id?p.diff.map(path=><div className="plan-diff" key={path}>
      <small>{pathText(path)}</small>
      <del>{displayField(before.draft,path,e)}</del>
      <ins>{displayField(p.draft,path,e)}</ins>
    </div>):<small>{failed?'上一版暂时无法读取，请从修订记录核对。':'正在核对上一版…'}</small>}
  </details>
}
function Packet({e}:{e:Editor}){
  const p=e.review!
  const d=p.data
  return <>
    <div className="plan-callout"><div className="split"><b>方案 v{d.number} · {d.origin==='model'?'负责人拟案':'手工拟案'}</b>
      <Pill state={d.state}>{d.state==='pending'?'待审核':label(d.state)}</Pill></div>
      <small>审核截止 {date(d.expires_at)} · 任务图基线 {d.graph_revision}</small>
      {e.row?.question&&<p>负责人追问 · {e.row.question}</p>}
      {p.comment&&<p>退回意见 · {p.comment}</p>}
      {p.note&&<p>{p.note}</p>}
      <Changes paths={p.diff}/>
      <Difference e={e} key={p.id}/>
    </div>
    <Document doc={p.draft}/>
    {p.work&&<Schedule work={p.work} draft={p.draft}/>}
    {!!p.budget_changes?.length&&<div className="plan-callout budget-diff">
      <b>需要补足本地执行次数</b>
      {p.budget_changes.map(b=><p key={b.account_id}>{scopeLabels[b.scope]} · {b.old_limit} → {b.new_limit} 次（增加 {b.new_limit-b.old_limit} 次）</p>)}
      <small>已考虑先前获批但尚未启动的任务。同一次执行在各级账户分别计数。调整仅涉及本机执行上限，API 额度不变。</small>
    </div>}
    <div className="plan-callout">{p.assumptions.map(x=><p key={x}>{x}</p>)}</div>
    <Candidates rows={p.candidates}/>
    <details><summary>核对审批摘要与基线</summary><code>{d.digest}</code><br/><code>{d.baseline}</code></details>
  </>
}
export type ChatPanel={
  history?:ConversationHistory,
  visible:boolean,
  done:()=>void,
  append:(id:string)=>void,
  reply?:{slot:HTMLDivElement,text:string,take:()=>void},
  saved:(id:string,draft:IntakeDetail['draft'])=>void,
}

function ChatReply({e,chat}:{e:Editor,chat:ChatPanel}){
  const {reply}=chat
  const question=e.step==='brief'&&!e.reviewing&&e.row?.question
  const revise=e.step==='review'&&e.reviewing&&!e.preview&&e.review
  if(!reply||(!question&&!revise)||e.dirty||e.comment||question&&e.doc.clarification)return null
  const answer=!!question
  const fits=reply.text.length>0&&reply.text.length<=600
  function fillMessage(){
    if(!reply||!fits)return
    e.to('brief')
    if(answer)e.patch({clarification:reply.text})
    else e.setComment(reply.text)
    reply.take()
    requestAnimationFrame(()=>e.root.current?.querySelector<HTMLTextAreaElement>('textarea')?.focus())
  }
  return createPortal(<div className="chat-reply">
    <div><small>{answer?'负责人追问':'方案 v'+e.review?.data.number+' · '+(e.doc.project_name||'待命名')}</small>
      <p>{reply.text.length>600?'请缩短到 600 字以内。':question||'可以在这里写下修改意见。'}</p></div>
    <Button disabled={!fits} onClick={fillMessage}>{answer?'填入答复':'填入改稿意见'}</Button>
  </div>,reply.slot)
}

function FromChat({e,chat}:{e:Editor,chat:ChatPanel}){
  const items=chat.history?.items.filter(i=>i.state==='completed')??[]
  if(!items.length)return null
  const add=(value:string)=>e.patch({goal:[e.doc.goal.trim(),value.trim()].filter(Boolean).join('\n')})
  return <details className="chat-references"><summary>从本次私聊选取内容 · {items.length} 轮</summary>
    <small>只把选中的文字加入委托目标。附件需单独选取，发送前可改写或移除。</small>
    {items.map(t=><div className="stack" key={t.turn_id}>
      <small>第 {t.sequence} 轮</small>
      {[t.text,t.answer].map((value,i)=>value&&<div key={i}>
        <p className="body-text">{value}</p>
        <Button disabled={[e.doc.goal.trim(),value.trim()].filter(Boolean).join('\n').length>2048} onClick={()=>add(value)}>
          {i?'引用 CEO 回复':'引用我的消息'}
        </Button>
      </div>)}
      {t.attachment&&<Button disabled={!!e.doc.material||!!e.doc.reference}
        onClick={()=>e.patch({material:t.attachment,valid_until:null})}>引用附件 · {t.attachment.name}</Button>}
    </div>)}
  </details>
}

function ReceiptTask({task}:{task:View<'tasks'>}){
  const {model}=useApp()
  const t=task.data
  const passed=t.state==='succeeded'&&!t.stale
  const review=passed&&model.all('reviews').filter(r=>r.data.status==='pass'&&
    r.data.request.task_id===task.id&&r.data.request.criteria_version===t.criteria_version).at(-1)
  const run=review&&model.find('runs',review.data.request.target_run_id)
  // A review also names inputs from earlier batches. Show only this accepted run's own outputs.
  const outputs=review&&run&&run.data.task_id===task.id&&run.data.state==='succeeded'?
    review.data.request.evidence.filter(item=>{
      if(item.kind!=='artifact'||!run.data.result_refs.some(ref=>
        ref.kind===item.kind&&ref.id===item.id&&ref.version===item.version))return false
      const file=model.find('artifacts',item.id)
      return file?.version===item.version&&file.data.run_id===run.id&&file.data.project_id===t.project_id&&
        file.data.available&&!file.data.stale&&file.data.sha256===item.sha256
    }):[]
  return <div className="chat-receipt-task">
    <div className="entry"><Pill state={t.stale?'stale':t.state}/><span className="entry-body">{title(task)}
      <small>{short(task.id)}{t.blocked_reason?' · '+t.blocked_reason:''}</small></span></div>
    {outputs.length>0?<details className="chat-output">
      <summary>本任务成果 · {outputs.length} 份</summary>
      {outputs.map(item=><ReadEvidence key={item.id+':'+item.version} evidence={item}/>)}
    </details>:passed&&<small>暂时没有可核验的成果文件。</small>}
  </div>
}

function Applied({e,chat}:{e:Editor,chat?:ChatPanel}){
  const r=e.receipt
  const {model,focus,go,close,inspect}=e.app
  if(!r)return <small>正在核对审批回执…</small>
  const a=r.data
  const mission=model.find('missions',a.mission_id)
  const append=a.operation==='append'
  if(e.row?.delivery)return <WorkReceipt e={e} append={chat?()=>chat.append(a.project_id):undefined}/>
  const approved=a.task_ids.map(id=>model.find('tasks',id))
  const verified=approved.filter(t=>t?.data.state==='succeeded'&&!t.data.stale).length
  return <div className="plan-pane">
    <div className="plan-callout"><b>方案 v{a.number} 已批准并{append?'追加任务':'建项'}</b>
      <p>方案审核与成果验收分别记录。此批准不授予模型执行或外部动作权限。</p></div>
    <Info rows={[['项目',model.name('projects',a.project_id)],['空间',model.name('spaces',a.space_id)],
      ['项目 ID',a.project_id],['执行身份',model.name('identities',a.identity_id)],['任务图','v'+a.graph_revision],
      ['本批验收',verified+' / '+a.task_ids.length+' 项通过'],['原目标验收',mission?.data.complete?'已完成':'尚未完成'],
      ['批准时间',date(a.applied_at)],['审批摘要',a.digest],['关联记录',a.trace_id]]}/>
    {a.task_ids.map(id=>{
      const t=model.find('tasks',id)
      if(chat&&t)return <ReceiptTask key={id} task={t}/>
      return t&&<button className="entry" key={id} onClick={()=>{close();focus(a.project_id);go('运行');inspect(t)}}>
        <Pill state={t.data.state}/><span className="entry-body">{title(t)}</span><ChevronRight/></button>
    })}
    {chat?<Button tone="soft" onClick={()=>chat.append(a.project_id)}>继续向这个项目追加任务<ArrowRight/></Button>:
      <div className="actions"><Button onClick={()=>{close();focus(a.project_id);go('空间');inspect(model.find('projects',a.project_id))}}>查看项目</Button>
      <Button tone="primary" onClick={()=>{close();focus(a.project_id);go('运行')}}>查看执行详情<ArrowRight/></Button></div>}
    <details><summary>已批准的方案 v{a.number}</summary><Packet e={e}/></details>
  </div>
}

export function EditorPane({initial,chat}:{initial:Initial,chat?:ChatPanel}){
  const e=useIntake(initial)
  const {step,review,row,pending,doc,app,preview}=e
  const [consent,setConsent]=useState(false)
  const [allowBudget,setAllowBudget]=useState(false)
  const [allowExecution,setAllowExecution]=useState(false)
  const [voiding,setVoiding]=useState(false)
  const direct=(row?.data.source??initial.source)?.prepared_at===null
  const append=!!doc.target
  const held=doc.target?app.model.find('mandates',doc.target.project_id)?.data.hold:doc.orchestration?.hold
  const outdated=drifted(app.model,doc.target)&&step!=='receipt'
  const operation=append?'追加':'建项'
  const requiresBudget=!!review?.budget_changes?.length
  const unsaved=e.dirty||!!e.comment||!!e.uncertain
  const guardUnload=!!chat&&unsaved
  useEffect(()=>{
    if(!guardUnload)return
    const warn=(ev:BeforeUnloadEvent)=>{ev.preventDefault();ev.returnValue=true}
    window.addEventListener('beforeunload',warn)
    return ()=>window.removeEventListener('beforeunload',warn)
  },[guardUnload])
  useEffect(()=>{
    if(row&&chat)chat.saved(row.intake_id,row.draft)
  },[row?.intake_id])
  useEffect(()=>{
    setAllowBudget(false);setConsent(false);setVoiding(false);setAllowExecution(false)
  },[review?.id,chat?.visible,step,e.offline,e.paused,outdated])
  const expired=review&&Date.parse(review.data.expires_at)<=Date.now()
  const waiting=e.watch||pending
  const lock=e.offline||e.busy||!!e.uncertain||!!waiting||!!e.paused||e.stale
  const editing=step==='brief'||step==='tasks'
  const previewing=preview?.type==='proposal.submit'||preview?.type==='proposal.create'
  const loaded=!initial.id||!!row
  const choices=[e.person?.data.primary_id,e.person?.data.backup_id].map(id=>app.model.find('connections',id))
  const plan=doc.receiver!=='manual'&&!e.reviewing
  const status=step==='send'?'发送预览':step==='confirm'?'确认'+operation:step==='receipt'?operation+'回执':previewing?'送审预览':row?label(row.data.state):'新草稿'
  return <form className="intake-editor" aria-busy={e.busy} data-step={step} data-unsaved={unsaved}
    data-guard-close={guardUnload}
    data-intake={row?.intake_id} data-uncertain={!!e.uncertain}
    aria-label={append?'追加任务方案':'建项方案'} ref={e.root} onSubmit={ev=>ev.preventDefault()}>
    {direct&&chat&&!lock&&!outdated&&!expired&&<ChatReply e={e} chat={chat}/>}
    {chat&&<div className="plan-path" aria-label="委托阶段">
      {['需求澄清','方案审核','授权','回执'].map((stage,i)=>{
        const current=step==='receipt'?3:step==='confirm'?2:step==='review'||e.reviewing?1:0
        return <span key={stage} className={i<=current?'visited':''} aria-current={i===current?'step':undefined}>{i+1} {stage}</span>
      })}
    </div>}
    <div className="split">
      <span className="plan-status"><Pill state={row?.data.state??'draft'}>{status}</Pill>
        {row&&<small>修订 {row.data.revision} · {short(row.intake_id)}</small>}{e.dirty&&<small>有未保存修改</small>}</span>
      {loaded&&editing&&<div className="plan-routes">
        <button type="button" aria-pressed={step==='brief'} onClick={()=>e.to('brief')}>委托内容</button>
        <button type="button" aria-pressed={step==='tasks'} onClick={()=>e.to('tasks')}>标准与任务</button>
      </div>}
    </div>
    {e.offline&&<ErrorNotice error="连接中断，已限制提交。恢复连接后请核对已有回执。"/>}
    {e.paused&&<p className="notice warning">全局已暂停，不能发起规划或建项。</p>}
    {e.stale&&!e.busy&&!waiting&&<div className="plan-callout">委托版本已更新。载入最新记录会放弃未保存修改。
      <Button onClick={e.reload}>载入最新版本</Button></div>}
    {!loaded&&!e.error&&<small>正在核对委托记录…</small>}
    {e.notice&&<p className="green" role="status">{e.notice}</p>}
    {waiting&&<div className="plan-callout" role="status"><b>规划请求处理中</b><small>关闭窗口不会重发请求。可从{chat?'本次私聊':'首页'}查看回执。</small></div>}
    {outdated&&<p className="notice warning" role="alert">目标项目已变化，原方案不能批准。请在委托内容中核对最新项目基线后重新送审。</p>}
    {e.latest&&['failed','unknown','cancelled'].includes(e.latest.data.state)&&!waiting&&<div className="plan-callout">
      <strong>最近一次规划 · {label(e.latest.data.state)} · {e.latest.data.reason}</strong>
      <small>{row?.last_error?row.last_error.pointer+' '+row.last_error.message:'请核对回执。没有自动重试或切换模型。'}</small></div>}
    {loaded&&<>
      {editing&&<fieldset className="planner-fields" disabled={!!lock}>
        {e.reviewing&&<Field name="退回意见" hint="退回时保存本次修改和意见。另存新版会让上一版失效。">
          <textarea maxLength={600} value={e.comment} placeholder="告诉负责人要修改什么…" onChange={ev=>e.setComment(ev.target.value)}/></Field>}
        {step==='brief'&&direct&&chat&&<FromChat e={e} chat={chat}/>}
        {step==='brief'?<Brief doc={doc} patch={e.patch} question={row?.question} feedback={row?.comment} direct={direct}/>:
          <Tasks doc={doc} patch={e.patch}/>}
        {plan&&<Field name="本次拟案连接" hint="预览拟案请求会先保存本地草稿。确认发送才调用所选连接。">
          <select value={e.choice??''} onChange={ev=>e.setRoute(ev.target.value)}>
            {!e.person?.data.primary_id&&<option value="">请先在设置中分配模型</option>}
            {choices.map((c,i)=>c&&<option key={c.id} value={c.id} disabled={!c.data.enabled||!c.data.verified}>
              {i?'备用':'主'} · {c.data.alias} · {c.data.model} · {price(c.data.ceiling_micro_usd??5000)}</option>)}
          </select>
        </Field>}
      </fieldset>}
      {step==='send'&&e.quote&&<Quote e={e}/>}
      {step==='review'&&(previewing?<><div className="plan-callout">结构检查已通过。送审后保留此版本，不会立即建项或执行。</div>
        <Document doc={doc}/></>:review&&<Packet e={e}/>)}
      {step==='confirm'&&review&&<>
        <div className="plan-callout"><b>批准方案 v{review.data.number} 并{append?'向所选项目追加任务':'建立项目'}</b><p>{review.work?(held?'核对下方执行人、模型、工具、凭据版本和最高费用，批准后等待你放行。':'核对下方执行人、模型、工具、凭据版本和最高费用，确认后自动启动。'):'批准后本地执行器可以领取任务。本次不批准任何外部动作。'}</p>
          <code>{review.data.digest}</code></div>
        <Packet e={e}/>
        {requiresBudget&&<label className="check"><input type="checkbox" checked={allowBudget} onChange={ev=>setAllowBudget(ev.target.checked)}/>
          同意按上表调整本地执行次数，不改变 API 额度。</label>}
        {review.work&&<label className="check"><input type="checkbox" checked={allowExecution} onChange={ev=>setAllowExecution(ev.target.checked)}/>
          我授权本版团队调用所列模型与工具、发送所列数据，最多 {review.work.calls} 次、{price(review.work.micro)}。成果另行验收。</label>}
        <label className="check"><input type="checkbox" checked={consent} onChange={ev=>setConsent(ev.target.checked)}/>
          我已核对本版内容、身份、材料和次数上限，同意{append?'向这个项目追加':'创建'}{held?'并等待放行':'并运行'+(review.work?'本批任务':'本地任务')}。</label>
      </>}
      {step==='receipt'&&<Applied e={e} chat={chat}/>}
      {!!row?.clarifications?.length&&<details className="plan-details"><summary>此前的澄清记录 · {row.clarifications.length} 轮</summary>
        {row.clarifications.map((x,i)=><div className="revision" key={i}><p>{x.question}</p><p>{x.answer}</p></div>)}</details>}
      <Archive e={e}/>
      <PlanningBills items={e.turns}/>
    </>}
    <footer className="modal-actions">
      <ErrorNotice error={e.error}/>
      {e.uncertain?<><span>提交结果待核对，使用相同请求编号。</span><Button disabled={e.busy||e.offline} onClick={e.verify}>核对原请求</Button></>:
      !loaded?<Button onClick={e.reload} disabled={e.busy||e.offline}>重新读取</Button>:
      waiting?<Button tone="danger" disabled={e.busy||!pending||e.offline} onClick={e.cancel}><Square/>中止拟案</Button>:
      editing?<>{e.reviewing?<><Button tone="quiet" onClick={e.reload}>放弃修改</Button>
          <Button disabled={!!lock||!!expired} onClick={e.sendBack}><RotateCcw/>确认退回</Button></>:
          <Button disabled={!!lock} onClick={e.save}>保存草稿</Button>}
        <Button tone={plan?'':'primary'} disabled={!!lock} onClick={e.previewManual}>{e.reviewing?'预览另存新版':'预览手工方案'}</Button>
        {plan&&<Button tone="primary" disabled={!!lock||!e.connection?.data.managed||!e.connection.data.verified||!e.connection.data.enabled}
          onClick={e.requestQuote}><Send/>预览拟案请求</Button>}</>:
      step==='send'?<><Button onClick={()=>e.to('brief')}>返回编辑</Button><Button tone="primary" disabled={!!lock} onClick={e.plan}>确认发送一次</Button></>:
      step==='review'&&previewing?<><Button onClick={()=>e.to('tasks')}>返回编辑</Button>
        <Button tone="primary" disabled={!!lock} onClick={e.finish}>{e.reviewing?'另存新版送审':'提交方案审核'}</Button></>:
      step==='review'&&review?<>{voiding?<><Button onClick={()=>setVoiding(false)}>取消作废</Button>
        <Button tone="danger" disabled={!!lock} onClick={()=>{setVoiding(false);e.expire()}}>确认作废本版</Button></>:
        <><Button tone="quiet" disabled={!!lock} onClick={()=>setVoiding(true)}>作废本版</Button>
        <Button disabled={!!lock} onClick={()=>e.to('brief')}>编辑与退回</Button>
        <Button tone="primary" disabled={!!lock||!!expired||outdated} onClick={()=>{setConsent(false);setAllowBudget(false);setAllowExecution(false);e.confirm()}}>核对{operation}范围</Button></>}</>:
      step==='confirm'?<><Button onClick={()=>e.to('review')}>返回审核</Button>
        <Button tone="primary" disabled={!consent||!!review?.work&&!allowExecution||requiresBudget&&!allowBudget||!!lock||!!expired||outdated} onClick={e.finish}><Check/>批准并{operation}</Button></>:
      <Button onClick={chat?chat.done:app.close}>{chat?'回到讨论':'完成'}</Button>}
    </footer>
  </form>
}
