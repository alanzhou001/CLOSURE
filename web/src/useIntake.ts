
import {useEffect,useRef,useState} from 'react'
import type {IntakeDetail as Detail,IntakeDraft as Draft,PlanningQuote,Command,ProposalApprove,WorkRecord,DeliveryDecision,View} from './contract.generated'
import {explain,RequestError} from './api'
import {useApp} from './ui'
import {blank,type Initial} from './PlanFields'

// A typed FEATURE_DISABLED is a refusal before any write. Unknown 5xx
// responses and failures *after* commit still require exact-key recovery.
const refused=(e:unknown)=>e instanceof RequestError&&e.status>0&&(e.status<500||e.code==='FEATURE_DISABLED')
type Step='brief'|'tasks'|'review'|'send'|'confirm'|'receipt'
type Replay={command:Command,key:ReturnType<typeof crypto.randomUUID>}
export function bound(q:Detail):ProposalApprove{
  const p=q.review!
  return {proposal_id:p.id,intake_id:q.intake_id,intake_version:q.version,digest:p.data.digest,
    baseline:p.data.baseline,graph_revision:p.data.graph_revision,
    ...(p.data.target_id?{target_id:p.data.target_id}:{})}
}

export function useIntake(initial:Initial){
  const app=useApp()
  const {workspace,model,session}=app
  const [row,setRow]=useState<Detail>()
  const [doc,setDoc]=useState<Draft>(()=>blank(initial,model.all('identities').find(p=>p.data.coordinator)?.id,
    model.find('spaces',initial.space)?.data.contact_id))
  const [step,setStep]=useState<Step>('brief')
  const [quote,setQuote]=useState<PlanningQuote>()
  const [dirty,setDirty]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [comment,setComment]=useState('')
  const [notice,setNotice]=useState('')
  const [uncertain,setUncertain]=useState<Replay>()
  const [preview,setPreview]=useState<Command>()
  const [route,setRoute]=useState('')
  const [compare,setCompare]=useState<Detail['review']>()
  const [turnId,setTurnId]=useState('')
  const active=useRef(false)
  const root=useRef<HTMLFormElement>(null)
  const id=row?.intake_id??initial.id
  const person=model.find('identities',doc.identity_id)
  const choice=route&&[person?.data.primary_id,person?.data.backup_id].includes(route)?route:person?.data.primary_id
  const connection=model.find('connections',choice)
  const data=model.find('intakes',id)
  const stale=!!row&&!!data&&row.version!==data.version
  const offline=session.state!=='ready'
  const paused=model.control?.data.paused
  const turns=id?model.all('turns').filter(t=>t.data.intake_id===id).sort((a,b)=>a.data.started_at.localeCompare(b.data.started_at)):[]
  const latest=turns.find(t=>t.id===turnId)??turns.at(-1)
  const pending=latest&&['queued','running'].includes(latest.data.state)?latest:undefined
  const review=row?.review
  const reviewing=row?.data.state==='review'
  const versions=model.all('proposals').filter(p=>p.data.intake_id===id).sort((a,b)=>b.data.number-a.data.number)
  const receipt=id?model.all('applications').find(p=>p.data.intake_id===id):undefined
  const resetView=()=>{
    const panel=root.current?.closest('.chat-plan')
    if(panel){panel.scrollTo({top:0});panel.closest('dialog')?.scrollTo({top:0})}
    else root.current?.closest('dialog')?.scrollTo({top:0})
  }
  useEffect(()=>{resetView()},[step,row?.data.state])
  function show(q:Detail,preferred?:Step){
    setRow(q);setDoc(q.draft);setDirty(false);setError('');setPreview(undefined)
    setQuote(undefined);setCompare(undefined);setComment('');setTurnId('')
    setStep(preferred??(q.data.state==='review'?'review':q.data.state==='applied'?'receipt':'brief'))
  }
  useEffect(()=>{
    if(!initial.id||offline)return
    const c=new AbortController()
    void workspace.api.intake(initial.id,undefined,c.signal).then(q=>{
      if(!c.signal.aborted&&!active.current&&!row)show(q)
    }).catch(e=>{if(!c.signal.aborted)setError(explain(e))})
    return ()=>c.abort()
  },[initial.id,workspace,offline,!!row])
  // A reload or disconnect can lose a push notification. Poll only for a specific accepted work ID.
  const watch=pending?.id||turnId
  useEffect(()=>{
    if(!watch||!id||offline)return
    let current=true
    let timer:number
    async function poll(){
      if(!current||!id)return
      try{
        const t=await workspace.api.resource('turns',watch)
        if(t.kind==='turns'&&!['queued','running'].includes(t.data.state)){
          const q=await workspace.api.intake(id)
          await workspace.refresh()
          if(!current)return
          show(q)
          setNotice(t.data.state==='completed'?q.data.state==='review'?'方案已生成，请核对后决定。':'负责人需要你补充口径。':
            '已结束 · '+(t.data.reason??t.data.state))
          return
        }
      }catch(e){if(current)setError(explain(e))}
      if(current)timer=window.setTimeout(poll,850)
    }
    timer=window.setTimeout(poll,300)
    return ()=>{current=false;window.clearTimeout(timer)}
  },[watch,workspace,id,offline])
  useEffect(()=>{
    if(offline||active.current||dirty||comment||uncertain||watch||!id||!stale||!row||step==='confirm'||step==='send')return
    let activeRead=true
    void workspace.api.intake(id).then(q=>{if(activeRead)show(q)}).catch(e=>{if(activeRead)setError(explain(e))})
    return ()=>{activeRead=false}
  },[stale,id,workspace,dirty,comment,watch,uncertain,offline,step,busy])
  // Delivery events can change while the signed intake itself stays immutable.
  const delivery=row?.delivery
  useEffect(()=>{
    if(!id||step!=='receipt'||!delivery||offline||busy||uncertain)return
    const signal=new AbortController()
    const waiting=['executing','blocked'].includes(delivery.state)
    const refresh=async()=>{
      if(signal.signal.aborted||active.current)return
      try{
        const q=await workspace.api.intake(id,undefined,signal.signal)
        if(q.delivery&&!active.current&&!signal.signal.aborted)setRow(previous=>
          previous?.delivery?.digest===q.delivery?.digest?previous:q)
      }catch(err){if(!signal.signal.aborted)setError(explain(err))}
    }
    if(receipt?.version!==delivery.version)void refresh()
    const timer=window.setInterval(()=>{if(document.visibilityState==='visible')void refresh()},waiting?1700:12000)
    return ()=>{signal.abort();window.clearInterval(timer)}
  },[id,step,delivery?.version,delivery?.state,receipt?.version,offline,busy,uncertain,workspace])
  function patch(change:Partial<Draft>){
    if('identity_id' in change)setRoute('')
    setDoc(current=>{
      const next={...current,...change}
      if(!next.orchestration)delete next.orchestration
      return next
    })
    setDirty(true);setPreview(undefined);setQuote(undefined);setNotice('');setError('')
  }
  function origin(){
    const link=initial.source
    if(!link||link.prepared_at!==null)return link??null
    const thread=model.find('conversations',link.conversation_id)
    if(!thread||thread.data.identity_id!==link.identity_id)throw Error('会话不匹配，请返回私聊核对。')
    return {...link,thread_version:thread.version}
  }
  function act(work:()=>Promise<void>){
    if(active.current)return
    active.current=true;setBusy(true);setError('');setNotice('')
    void work().catch(e=>{
      const path=e instanceof RequestError?e.issues[0]?.pointer:''
      if(path?.startsWith('/payload/draft/')){
        const task=/^\/payload\/draft\/(tasks|criteria)/.test(path)
        setStep(task?'tasks':'brief')
        setPreview(undefined);setQuote(undefined)
      }else if(step==='confirm'&&refused(e)){
        setStep('review');setPreview(undefined)
      }
      setError(explain(e))
      if(e instanceof RequestError&&e.status===409)void workspace.refresh()
    }).finally(()=>{setBusy(false);active.current=false})
  }
  async function write(command:Command,key=crypto.randomUUID()){
    let committed=false
    try{
      const result=await workspace.commit(command,key)
      committed=true
      const ident=command.type==='intake.open'?result.resource.id:command.type==='proposal.create'?result.id_map.intake:id!
      const current=await workspace.api.intake(ident)
      setUncertain(undefined)
      return {result,current}
    }catch(e){
      // The command may have committed before either the response or the detail refresh failed.
      if(committed||!refused(e))setUncertain({command,key})
      else setUncertain(undefined)
      throw e
    }
  }
  async function ensure(){
    if(row&&!dirty)return row
    const command:Command=row
      ?{type:'intake.save',payload:{intake_id:row.intake_id,draft:doc},expected_version:row.version}
      :{type:'intake.open',payload:{draft:doc,source:origin()},expected_version:null}
    const {current}=await write(command)
    show(current,step)
    return current
  }
  const save=()=>act(async()=>{
    await ensure()
    setNotice('草稿已保存在本机。')
  })
  const previewManual=()=>act(async()=>{
    const plan:Command=row?{type:'proposal.submit',expected_version:row.version,
      payload:{intake_id:row.intake_id,draft:doc,prior_id:row.review?.id??null,prior_digest:row.review?.data.digest??null}}
      :{type:'proposal.create',expected_version:null,payload:{draft:doc,source:origin()}}
    await workspace.api.preview(plan)
    setPreview(plan);setStep('review')
  })
  const requestQuote=()=>act(async()=>{
    if(!choice)throw Error('请先为接收人分配可用模型。')
    const q=await ensure()
    const scope=await workspace.api.quote(q.intake_id,choice)
    if(scope.version!==q.version)throw Error('内容已更新，请重新核对。')
    setQuote(scope);setStep('send')
  })
  async function post(command:Command,key?:Replay['key']){
    const {result:r,current}=await write(command,key)
    show(current)
    if(command.type==='intake.plan'){
      setRoute('');setTurnId(r.resource.id)
      setNotice('已提交一次规划请求。关闭后仍可在原委托中继续。')
    }else if(command.type==='delivery.decide'){
      setNotice({accept:'本版成果已签收。',return:'已退回受影响的任务，原版本记录保留。',stop:'已停止新的执行。'}[command.payload.action])
    }else if(command.type==='review.submit'){
      setNotice('已提交本项独立评审。')
    }else if(command.type==='proposal.return'){
      setNotice('已退回。可继续手工修订，或主动发起下一次拟案。')
    }else if(command.type==='proposal.approve_apply'){
      setNotice(current.draft.target?'已追加。下方仅列出这批任务。':'已建项。下方可查看执行与验收进度。')
    }else if(command.type==='proposal.submit'||command.type==='proposal.create'){
      setNotice('已送审。批准前不会创建任务。')
    }
  }
  const plan=()=>act(async()=>{
    if(!quote)return
    const {version,intake_id,connection_id,scope_digest,ceiling_micro_usd}=quote
    await post({type:'intake.plan',expected_version:version,payload:{intake_id,connection_id,scope_digest,ceiling_micro_usd}})
  })
  const cancel=()=>act(async()=>{
    if(!pending||!id)return
    await post({type:'intake.cancel',expected_version:pending.version,payload:{intake_id:id,turn_id:pending.id}})
  })
  const sendBack=()=>act(async()=>{
    if(!row||!review)return
    if(!comment.trim())throw Error('请说明希望修改的内容。')
    await post({type:'proposal.return',expected_version:review.version,
      payload:{...bound(row),draft:doc,comment:comment.trim()}})
  })
  const confirm=()=>act(async()=>{
    if(!row||!review||dirty||stale)return
    const command:Command={type:'proposal.approve_apply',expected_version:review.version,payload:{...bound(row),
      ...(review.execution_digest?{execution_digest:review.execution_digest}:{}),
      ...(review.budget_changes?{budget_changes:review.budget_changes}:{})}}
    await workspace.api.preview(command)
    setPreview(command);setStep('confirm')
  })
  const decide=(delivery:WorkRecord,action:DeliveryDecision["action"],task_id:string|null,comment:string)=>act(async()=>{
    await post({type:'delivery.decide',expected_version:delivery.version,payload:{
      application_id:delivery.application_id,digest:delivery.digest,action,task_id,comment:comment.trim()}})
  })
  const assess=(review:View<'reviews'>,failed:string,reason:string)=>act(async()=>{
    const req=review.data.request
    await post({type:'review.submit',expected_version:review.version,payload:{
      review_id:req.review_id,task_id:req.task_id,target_run_id:req.target_run_id,snapshot_id:req.snapshot_id,
      criteria_version:req.criteria_version,manifest_hash:req.manifest_hash,evidence:req.evidence,
      checks:req.required_checks.filter(c=>!failed||c.key===failed).map(c=>({key:c.key,evidence:req.evidence})),
      verdict:failed?'fail':'pass',reason:reason.trim()}})
  })
  const expire=()=>act(async()=>{
    if(!row||!review)return
    await post({type:'proposal.expire',expected_version:review.version,payload:bound(row)})
  })
  const finish=()=>act(async()=>{if(preview)await post(preview)})
  const reload=()=>act(async()=>{
    await workspace.refresh()
    if(id)show(await workspace.api.intake(id))
  })
  const verify=()=>act(async()=>{if(uncertain)await post(uncertain.command,uncertain.key)})
  const showPast=(v:string)=>act(async()=>{setCompare(v&&id?(await workspace.api.intake(id,v)).review:null)})
  function to(s:Step){
    setPreview(undefined);setQuote(undefined);setNotice('');setError('');setStep(s)
  }
  return {app,doc,patch,row,review,step,to,quote,busy,error,notice,dirty,uncertain,pending,turns,latest,preview,route,choice,connection,
    person,setRoute,compare,showPast,comment,setComment,stale,offline,paused,reviewing,versions,receipt,root,watch,
    decide,assess,save,previewManual,requestQuote,plan,cancel,sendBack,confirm,expire,finish,reload,verify}
}
