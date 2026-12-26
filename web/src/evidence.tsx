import { useEffect, useRef, useState } from 'react'
import { Check, Eye, FileUp, Loader, ShieldCheck } from 'lucide-react'
import type { BudgetReconcile, Evidence, KnowledgeVersionView, ReconcileItem, ReviewSubmit, View } from './contract.generated'
import { ActionForm, Button, ErrorNotice, Field, Fields, Info, Options, Pill, many, number, str, useApp } from './ui'
import { artifactEvidence, date, short, title, utc } from './model'
import { Reason } from './forms'
import { explain } from './api'

export function ImportFile({item}:{item?:View<'knowledge'>}) {
  const {project,workspace,notify,close,model}=useApp()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [file,setFile]=useState<File>()
  const lastFile=useRef<File|undefined>(undefined)
  const uploadKey=useRef(crypto.randomUUID())
  const submission=useRef<{body:string,key:ReturnType<typeof crypto.randomUUID>}|undefined>(undefined)
  const [text,setText]=useState('')
  const [fileOnly,setFileOnly]=useState(false)
  const [existing,setExisting]=useState('')
  const projectId=item?.data.project_id??project?.id
  const known=model.within('artifacts',projectId).filter(f=>f.data.available&&!f.data.stale)
  return <form className="stack" aria-busy={busy} onSubmit={async e=>{
    e.preventDefault()
    if(busy || !projectId)return
    setBusy(true);setError('')
    try {
      const ready=known.find(r=>r.id===existing)
      if(!file && !ready)throw new Error('请选择可信来源。')
      const artifact=ready ?? await workspace.api.upload(projectId,file!,uploadKey.current)
      if(!ready) {
        setExisting(artifact.id)
        await workspace.refresh()
      }
      if(!fileOnly){
        const command={type:'knowledge.propose',expected_version:item?.version??null,payload:{
          project_id:projectId,item_id:item?.id??null,base_revision:item?.data.accepted_revision??0,
          visibility:item?.data.visibility??'project',body:text,
          provenance:[{id:artifact.id,kind:'artifact',version:artifact.version}],
        }} satisfies import('./contract.generated').Command
        const body=JSON.stringify(command)
        if(submission.current?.body!==body)submission.current={body,key:crypto.randomUUID()}
        await workspace.commit(command,submission.current.key)
      }
      close();notify(fileOnly?'已导入并校验文件':'已提议知识，等待独立核验。')
    } catch(e){setError(explain(e))}finally{setBusy(false)}
  }}>
    <p className="muted">文件先独立导入并校验 SHA-256，随后提交带版本来源的知识。提议者不能自审。</p>
    <fieldset className="bare stack" disabled={busy}>
    <Field name="本地文件" hint="不超过 1 MiB，文本使用 UTF-8。">
      <input type="file" onChange={async e=>{
        const next=e.currentTarget.files?.[0]
        lastFile.current=next
        uploadKey.current=crypto.randomUUID()
        setFile(next);setExisting('');setError('');setText('')
        if(next && next.size<=60000 && (next.type.startsWith('text/')||/\.(csv|md|txt|json)$/i.test(next.name))) {
          try{
            const decoded=new TextDecoder('utf-8',{fatal:true}).decode(await next.arrayBuffer())
            if(lastFile.current===next)setText(decoded)
          }
          catch{setError('文件不是有效的 UTF-8 文本。')}
        }else setText('')
      }}/>
    </Field>
    {!!known.length&&<Field name="或引用已导入文件">
      <select value={existing} onChange={e=>setExisting(e.target.value)}>
        <Options items={known} placeholder="使用新文件" display={r=>title(r)+' · '+short(r.id)}/></select></Field>}
    {!item&&<label className="check"><input type="checkbox" checked={fileOnly} onChange={e=>setFileOnly(e.target.checked)}/>仅导入文件</label>}
    {!fileOnly&&<Field name="知识正文" hint="复现时保留 CSV 原文（包括末行换行），避免误改固定输入。">
      <textarea rows={6} required maxLength={60000} value={text} onChange={e=>setText(e.target.value)}/></Field>}
    </fieldset>
    <ErrorNotice error={error}/>
    <div className="modal-actions"><Button disabled={busy} onClick={close}>取消</Button>
      <Button tone="primary" type="submit" disabled={busy||!projectId}>{busy?<Loader className="spin"/>:<FileUp/>}
        {fileOnly?'导入文件':item?'提议新版本':'导入并提议'}</Button>
    </div>
  </form>
}

export function Sharing({item,version,share}:{item:View<'knowledge'>,version:View<'knowledge_versions'>,share?:KnowledgeVersionView['shares'][number]}){
  const {model}=useApp()
  return <ActionForm preview danger={!!share} submit={share?'撤销分享':'分享此版本'} build={d=>({
    type:'knowledge.share',expected_version:item.version,payload:{
      action:share?'revoke':'share',version_id:version.id,target_project_id:share?.target_project_id??str(d,'target'),
      purpose:share?.purpose??str(d,'purpose'),expires_at:share?share.expires_at:utc(str(d,'expires')),
    },
  })}>
    <p>固定知识 v{version.data.revision} · {short(version.id)}。分享不包含来源附件和以后的修订。</p>
    {share?<p>撤销对「{model.name('projects',share.target_project_id)}」的分享将使相关工作失效。</p>:<>
      <Field name="接收项目"><select name="target" required><Options items={model.all('projects').filter(x=>x.id!==item.data.project_id&&x.data.state==='active')}/></select></Field>
      <Field name="用途"><input name="purpose" required/></Field>
      <Field name="有效期"><input type="datetime-local" name="expires"/></Field>
    </>}
  </ActionForm>
}

export function ReadEvidence({evidence,reviewId}:{evidence:Evidence,reviewId?:string}){
  const {workspace}=useApp()
  const [text,setText]=useState<string>()
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  useEffect(()=>{setText(undefined);setError('')},[evidence.id,evidence.version,reviewId])
  return <div className="evidence">
    <div className="split">
      <span>{evidence.kind} · {short(evidence.id)} · v{evidence.version}</span>
      <Button disabled={busy} onClick={async()=>{
        setError('')
        if(text!==undefined){setText(undefined);return}
        setBusy(true)
        try {
          const bytes=await workspace.api.content(evidence,reviewId)
          try{setText(new TextDecoder('utf-8',{fatal:true}).decode(bytes))}
          catch{setText('二进制文件，摘要已验证。')}
        }catch(e){setError(explain(e));setText(undefined);await workspace.refresh()}
        finally{setBusy(false)}
      }}><Eye/>{text!==undefined?'收起':'验证并查看'}</Button>
    </div>
    <small className="mono">{evidence.sha256}</small>
    {text!==undefined&&<><p className="verified"><ShieldCheck/> SHA-256 一致</p><pre>{text}</pre></>}
    <ErrorNotice error={error}/>
  </div>
}

export function Review({row}:{row:View<'reviews'>}) {
  const {model}=useApp()
  const current=model.find('reviews',row.id)
  const req=row.data.request
  if(!current || current.version!==row.version || current.data.status!=='pending')return <ErrorNotice error="此指派已失效，请返回查看当前评审。"/>
  return <ActionForm submit="提交独立评审" build={d=>{
    const verdict=str(d,'verdict') as ReviewSubmit['verdict']
    const all=new Set<Evidence>()
    const checks=req.required_checks.flatMap(({key})=>{
      const evidence=many(d,'check-'+key).map(i=>req.evidence[Number(i)])
      if(!evidence.length && verdict==='pass')throw new Error('每一项必需检查都要引用证据。')
      for(const proof of evidence)all.add(proof)
      return evidence.length?[{key,evidence}]:[]
    })
    if(verdict==='fail'&&!checks.length)throw new Error('请标出失败的检查及对应证据。')
    return {type:'review.submit',expected_version:row.version,payload:{
      review_id:req.review_id,task_id:req.task_id,target_run_id:req.target_run_id,snapshot_id:req.snapshot_id,
      criteria_version:req.criteria_version,manifest_hash:req.manifest_hash,checks,verdict,evidence:[...all],reason:str(d,'reason'),
    }}
  }}>
    <h3>{model.name('tasks',req.task_id)}</h3>
    <Info rows={[['图版本',req.graph_revision],['标准版本',req.criteria_version],['固定输入',req.input_manifest_hash]]}/>
    {req.evidence.map(e=><ReadEvidence key={e.id} evidence={e} reviewId={row.id}/>)}
    {req.required_checks.map(c=><fieldset key={c.key} className="mapping"><legend>{c.key} · {c.text}</legend>
      {req.evidence.map((e,i)=><label key={e.id} className="check">
        <input type="checkbox" name={'check-'+c.key} value={i}/>{e.kind} · {short(e.id)} · v{e.version}
      </label>)}
    </fieldset>)}
    <Field name="评审结论"><select required name="verdict" defaultValue=""><option value="">请选择</option>
      <option value="pass">通过</option><option value="fail">不通过</option><option value="abstain">无法判定，弃权</option></select></Field>
    <Reason/>
  </ActionForm>
}

export function ApprovalSummary({row}:{row:View<'approvals'>}){
  const {model}=useApp()
  const {object,action_digest}=row.data
  const action=object.action
  return <div className="stack">
    <div className="actions"><Pill state={row.data.status}/><Pill>{action.mode==='simulated'?'本地模拟':'真实动作'}</Pill></div>
    <Info rows={[
      ['用途',object.purpose],['意图',object.intent_id],['目标',action.mode==='simulated'?action.target.namespace+' / '+action.target.slot:action.target.destination],
      ['工具',model.name('capabilities',action.tool_id)+' · v'+action.tool_revision],
      ['预算上限',object.budget_cap.map(m=>m.amount+' '+m.unit).join(' · ')],['适用范围',object.scope.kind+' · '+object.scope.id],
      ['关联账户',object.account_refs.map(a=>a.id+' · v'+a.version).join('\n')],['期限',date(object.expires_at)],
      ['策略版本',object.policy_version],['工具绑定',object.tool_binding_hash],
      ['输入摘要',object.input_manifest],['审批摘要',action_digest],['已消费',row.data.consumed_by??'否'],
    ]}/>
    <pre>{JSON.stringify(action.params,null,2)}</pre>
    {action.mode==='simulated'&&<ReadEvidence evidence={action.params.artifact_version}/>}
  </div>
}

export function Approval({row,approve}:{row:View<'approvals'>,approve:boolean}){
  const {model}=useApp()
  if(model.find('approvals',row.id)?.version!==row.version)return <ErrorNotice error="审批状态已变化，请重新读取。"/>
  return <ActionForm submit={approve?'批准此动作':'拒绝此动作'} danger={!approve} build={()=>({
    type:'approval.resolve',expected_version:row.version,payload:{
      approval_id:row.id,action_digest:row.data.action_digest,verdict:approve?'approved':'denied',
    },
  })}>
    <ApprovalSummary row={row}/>
    <label className="check"><input type="checkbox" required/>我已核对目标、参数、账户和期限，仅决定本次请求。</label>
  </ActionForm>
}

export function Reconcile({row}:{row:View<'reconciliations'>}){
  return <ActionForm preview submit="提交核对" build={d=>{
    const items:ReconcileItem[]=[], request_reapproval:string[]=[]
    for(const item of row.data.items){
      const outcome=str(d,item.id) as ReconcileItem['outcome']
      if(!outcome)continue
      const evidence:Evidence[]=outcome==='unresolved'?[]:[{
        kind:'receipt',id:str(d,'id-'+item.id),version:number(d,'version-'+item.id),sha256:str(d,'hash-'+item.id),
      }]
      items.push({attempt_id:item.id,intent_id:item.intent_id,expected_version:item.version,
        outcome,evidence,reason:str(d,'reason-'+item.id)})
      if(outcome==='no_effect_confirmed'&&d.get('new-'+item.id))request_reapproval.push(item.id)
    }
    if(!items.length)throw new Error('请至少选择一项填写核对结论。')
    return {type:'run.reconcile',expected_version:row.version,payload:{case_id:row.id,run_id:row.data.run_id,items,request_reapproval}}
  }}>
    <p>用本机 <code>python -m closure receiver</code> 核对独立接收凭证。未选择的条目保持原状态。费用另在预留明细中处理。</p>
    {row.data.items.map(item=><div key={item.id} className="subform">
      <h3>尝试 {short(item.id)} <Pill state={item.state}/></h3>
      <Field name="核对结论"><select name={item.id} defaultValue="">
        <option value="">不修改</option><option value="unresolved">仍未核清</option>
        <option value="effect_confirmed">已发生</option><option value="no_effect_confirmed">确未发生</option>
      </select></Field>
      <Fields>
        <Field name="接收凭证 UUID"><input name={'id-'+item.id} defaultValue={item.evidence[0]?.id}/></Field>
        <Field name="凭证版本"><input type="number" min={1} name={'version-'+item.id} defaultValue={item.evidence[0]?.version??1}/></Field>
        <Field name="凭证 SHA-256" wide><input name={'hash-'+item.id} defaultValue={item.evidence[0]?.sha256}/></Field>
      </Fields>
      <Field name="核对依据"><input name={'reason-'+item.id}/></Field>
      <label className="check"><input type="checkbox" name={'new-'+item.id}/>确未发生时请求新审批</label>
    </div>)}
  </ActionForm>
}

export function Charge({row,detail}:{row:View<'reservations'>,detail:string}){
  const {model}=useApp()
  const account=model.find('budgets',row.data.account_id)
  const task=model.find('tasks',model.find('runs',row.data.run_id)?.data.task_id)
  const files=model.within('artifacts',task?.data.project_id).filter(f=>f.data.available&&!f.data.stale)
  const [outcome,setOutcome]=useState<BudgetReconcile['outcome']>('unresolved')
  if(!account)return <ErrorNotice error="尚未载入对应账户。"/>
  return <ActionForm preview submit="核对费用" build={d=>{
    const proof=files.find(a=>a.id===str(d,'proof'))
    return {type:'budget.reconcile',expected_version:row.version,payload:{
      reservation_id:row.id,detail_id:detail,unit:account.data.unit,outcome,
      amount:outcome==='unresolved'?null:number(d,'amount'),evidence:proof?[artifactEvidence(proof)]:[],reason:str(d,'reason'),
    }}
  }}>
    <Field name="费用处理"><select value={outcome} onChange={e=>setOutcome(e.target.value as typeof outcome)}>
      <option value="unresolved">仍未知，保留占额</option><option value="actual">实耗</option><option value="capped">按上限估计核销</option>
    </select></Field>
    {outcome!=='unresolved'&&<>
      <Field name={'金额 · '+account.data.unit}><input name="amount" type="number" min={0} required/></Field>
      <Field name="账单证据"><select required name="proof"><Options items={files} placeholder="选择已导入的凭证" display={r=>title(r)+' · '+short(r.id)}/></select></Field>
    </>}
    <Reason/>
  </ActionForm>
}

export function KnowledgeActions({row}:{row:View<'knowledge_versions'>}){
  const {open,model}=useApp()
  const item=model.find('knowledge',row.data.item_id)
  if(!item)return null
  const review=(verdict:'accepted'|'rejected')=>open('独立核验',<ActionForm submit={verdict==='accepted'?'接受此版本':'驳回此版本'}
    build={d=>({type:'knowledge.review',expected_version:item.version,payload:{version_id:row.id,verdict,reason:str(d,'reason')}})}>
    <p>{row.data.body}</p><Reason/></ActionForm>)
  return <>
    <div className="actions">
      {row.data.status==='proposed'&&(row.data.author_run_id?
        <><Button tone="primary" onClick={()=>review('accepted')}><Check/>接受</Button><Button onClick={()=>review('rejected')}>驳回</Button></>:
        <small>等待独立核验。本人提议的内容不能自审。</small>)}
      {row.data.status==='accepted'&&<Button onClick={()=>open('定向分享',<Sharing item={item} version={row}/>)}>分享版本</Button>}
      <Button onClick={()=>open('修订知识',<ImportFile item={item}/>)}>修订知识</Button>
    </div>
    {row.data.shares.map(share=><div className="subform" key={share.id}>
      <strong>{model.name('projects',share.target_project_id)}</strong>
      <p>{share.purpose} · {share.expires_at?date(share.expires_at):'长期'}</p>
      {share.revoked_at?<Pill state="revoked"/>:
        share.expires_at&&Date.parse(share.expires_at)<=Date.now()?<Pill state="expired"/>:
        <Button onClick={()=>open('撤销分享',
        <Sharing item={item} version={row} share={share}/>)}>撤销分享</Button>}
    </div>)}
    <h3>来源</h3>
    {row.data.provenance.map(p=><span key={p.id}>{p.kind} · {short(p.id)} · v{p.version}</span>)}
  </>
}
