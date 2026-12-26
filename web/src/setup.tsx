import { useRef, useState } from 'react'
import { Check, Circle, Loader, MoveRight } from 'lucide-react'
import { Button, ErrorNotice, Field, Fields, str, useApp } from './ui'
import { defaultLimits, Model } from './model'
import { explain } from './api'
import type { Command, CommandResult } from './contract.generated'
import type { Workspace } from './store'

const stages = ['登记确定性运行时与独立核验策略', '创建空间、目标和首项目', '创建作者并授予最小权限', '设置模拟额度', '登记本地执行器']
type Answers = {space:string, project:string, name:string}

type Steps=Map<string,{key:ReturnType<typeof crypto.randomUUID>,command:Command,result?:CommandResult}>
async function setup(workspace: Workspace, input: Answers, step:(stage:number)=>void,
                     saved:Steps) {
  const run = async (label: string, command: Command) => {
    const item = saved.get(label) ?? {key:crypto.randomUUID(),command,result:undefined}
    saved.set(label,item)
    if (!item.result) item.result = await workspace.commit(item.command,item.key)
    return item.result
  }
  const current = () => new Model(workspace.get().data)
  const global = current().control?.data.global_scope_id
  if (!global) throw new Error('缺少全局控制记录，请先刷新。')
  step(0)
  const capability = async (kind:'runtime'|'policy',alias:string,config_ref:string) => {
    const existing = current().all('capabilities').find(x => x.data.alias===alias && x.data.kind===kind)
    if (existing) {
      if (existing.data.mode !== 'simulated' || !existing.data.enabled || existing.data.kind !== kind) {
        throw new Error(`请先在设置中检查 ${alias} 的模式、类型与启用状态。`)
      }
      return existing.id
    }
    return (await run(alias,{type:'capability.configure',expected_version:null,
      payload:{mode:'simulated',kind,alias,config_ref,enabled:true,capability_id:null}})).resource.id
  }
  const runtime_id=await capability('runtime','det_csv','deterministic.csv')
  const policy_id=await capability('policy','det_review','deterministic.review')
  step(1)
  const space_id=(await run('space',{type:'space.create',expected_version:null,payload:{name:input.space}})).resource.id
  const mission = await run('mission',{type:'mission.create',expected_version:null,payload:{
    space_id,objective:'复现样本均值并生成可追溯报告',deadline:null,first_project:{name:input.project},
    acceptance:[{key:'calculation',text:'计算正确'},{key:'traceability',text:'报告可追溯'}],
  }})
  const project_id=mission.changed_refs.find(x=>x.kind==='project')?.id ??
    current().find('missions',mission.resource.id)?.data.first_project_id
  if (!project_id) throw new Error('未能核实首项目。请核对空间中的创建记录。')
  step(2)
  const agent=(await run('agent',{type:'agent.create',expected_version:null,payload:{
    project_id, allocations:[],spec:{name:input.name,role:'复现作者',kind:'persistent',ttl_seconds:null,
      objective:'根据固定输入计算统计量，并按要求输出报告',runtime_id,policy_id,model_id:null,
      fallback_model_ids:[],skill_ids:[],tool_ids:[],context_scope_ids:[project_id],limits:defaultLimits,
      instructions:'仅使用已核准的本地材料，保留来源。'},
  }})).resource.id
  for (const id of [runtime_id,policy_id]) {
    await run('grant-'+id,{type:'grant.configure',expected_version:null,payload:{
      grant_id:null,action:'grant',capability_id:id,principal_id:agent,scope:{kind:'project',id:project_id},expires_at:null,
      actions:id===runtime_id ? ['runtime.execute'] : ['context.read','artifact.read','artifact.upload','knowledge.read'],
    }})
  }
  step(3)
  const account=current().all('budgets').find(r=>r.data.scope.kind==='global' && r.data.unit==='calls' && r.data.mode==='simulated')
  const parent_id=account?.id ?? (await run('global',{type:'budget.configure',expected_version:null,payload:{
    account_id:null,scope:{kind:'global',id:global},mode:'simulated',unit:'calls',limit_amount:1000,parent_id:null,
  }})).resource.id
  await run('project',{type:'budget.configure',expected_version:null,payload:{
    account_id:null,scope:{kind:'project',id:project_id},mode:'simulated',unit:'calls',limit_amount:10,parent_id,
  }})
  step(4)
  await run('worker',{type:'worker.register',expected_version:null,payload:{
    name:'本地复现执行器',project_ids:[project_id],runtime_ids:[runtime_id],expires_at:new Date(Date.now()+7*86400000).toISOString(),
  }})
  return project_id
}

export function Setup() {
  const { workspace, focus, close, notify }=useApp()
  const [stage,setStage]=useState(-1)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const saved=useRef<Steps>(new Map())
  const input=useRef<Answers | null>(null)
  return <form className="stack" aria-busy={busy} onSubmit={async event=>{
    event.preventDefault()
    if(busy)return
    const data=new FormData(event.currentTarget)
    input.current ??= {space:str(data,'space'),project:str(data,'project'),name:str(data,'name')}
    setBusy(true)
    setError('')
    try {
      const id=await setup(workspace,input.current,setStage,saved.current)
      focus(id)
      close()
      notify('复现环境已登记，请在本机引导执行器并导入 CSV。')
    } catch (e) {setError(explain(e))} finally {setBusy(false)}
  }}>
    <p className="muted">复现单列 CSV 的均值。验收标准为「计算正确」和「报告可追溯」。仅使用本地模拟能力，不调用真实模型。</p>
    <fieldset className="bare" disabled={stage!==-1}>
      <Fields>
        <Field name="空间名称"><input name="space" required defaultValue="科研复现"/></Field>
        <Field name="首项目名称"><input name="project" required defaultValue="样本均值复现"/></Field>
        <Field name="作者名称" wide><input name="name" required defaultValue="复现助手"/></Field>
      </Fields>
    </fieldset>
    <div className="checklist">{stages.map((name,n)=>
      <div key={name} className={n<stage?'done':''}>
        {n<stage ? <Check/> : n===stage && busy ? <Loader className="spin"/> : <Circle/>}{name}
      </div>)}</div>
    <small>项目限额 10 次模拟调用。仅在缺少模拟总账户时创建上限 1000 次的账户。执行器登记 7 天，凭据另由本机安全引导。各步骤独立提交，已完成步骤不会回滚。</small>
    <ErrorNotice error={error}/>
    <footer className="modal-actions"><Button onClick={close} disabled={busy}>取消</Button>
      <Button type="submit" tone="primary" disabled={busy}>{busy?'正在登记…':error?'继续未完成步骤':'创建复现环境'}<MoveRight/></Button>
    </footer>
  </form>
}
