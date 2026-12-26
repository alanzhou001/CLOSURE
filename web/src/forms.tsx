import { useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { AgentSpec, CapabilityConfigure, Command, Criterion, EntityState, GrantConfigure, Limits, MoneyCap, Scope, View } from './contract.generated'
import { ActionForm, Button, Field, Fields, Options, many, number, str, useApp } from './ui'
import { defaultLimits, label, localDate, refOf, scopeLabels, short, title, utc } from './model'

export function Named({kind, parent}: {kind:'space'|'project'|'team',parent?:string}) {
  const {close,focus}=useApp()
  return <ActionForm build={data=>{
    const name=str(data,'name')
    if(kind==='space')return {type:'space.create',expected_version:null,payload:{name}}
    if(!parent)throw new Error('请先选择所属范围。')
    return kind==='team'?{type:'team.create',expected_version:null,payload:{name,project_id:parent}}:
      {type:'project.create',expected_version:null,payload:{name,mission_id:parent}}
  }} onDone={receipt=>{if(kind==='project')focus(receipt.resource.id);close()}}>
    <Field name="名称"><input required name="name" maxLength={240}/></Field>
  </ActionForm>
}

export function Rename({project}:{project:View<'projects'>}) {
  return <ActionForm preview build={d=>({type:'project.revise',expected_version:project.version,
    payload:{project_id:project.id,name:str(d,'name'),reason:str(d,'reason')}})}>
    <Field name="项目名称"><input name="name" required defaultValue={project.data.name}/></Field>
    <Reason/>
  </ActionForm>
}

export function MissionForm({mission,space}:{mission?:View<'missions'>,space?:string}) {
  const {model,close,focus}=useApp()
  const [criteria,setCriteria]=useState<Criterion[]>(mission?.data.acceptance ?? [{key:'result',text:''}])
  const update=(i:number,change:Partial<Criterion>)=>setCriteria(criteria.map((x,j)=>i===j?{...x,...change}:x))
  return <ActionForm preview submit={mission?'修订标准':'创建目标和首项目'} build={d=>{
    const shared={objective:str(d,'objective'),acceptance:criteria,deadline:utc(str(d,'deadline'))}
    if(mission)return {type:'mission.revise',expected_version:mission.version,
      payload:{...shared,mission_id:mission.id,reason:str(d,'reason')}}
    return {type:'mission.create',expected_version:null,payload:{...shared,space_id:str(d,'space'),first_project:{name:str(d,'project')}}}
  }} onDone={r=>{if(r.id_map.first_project)focus(r.id_map.first_project);close()}}>
    {!mission&&<Fields>
      <Field name="所属空间"><select name="space" required defaultValue={space}>
        <Options items={model.all('spaces').filter(x=>x.data.state==='active')}/></select></Field>
      <Field name="首项目名称"><input required name="project"/></Field>
    </Fields>}
    <Field name="目标"><textarea name="objective" required defaultValue={mission?.data.objective}/></Field>
    <Field name="截止时间（可选）"><input type="datetime-local" name="deadline" defaultValue={localDate(mission?.data.deadline)}/></Field>
    <div className="split"><h3>验收标准</h3><Button onClick={()=>setCriteria([...criteria,{key:'criterion'+(criteria.length+1),text:''}])}><Plus/>添加标准</Button></div>
    {criteria.map((criterion,i)=><div className="preset" key={i}>
      <Field name="标识"><input required value={criterion.key} onChange={e=>update(i,{key:e.target.value})} placeholder="英文标识"/></Field>
      <Field name="标准内容"><input required value={criterion.text} onChange={e=>update(i,{text:e.target.value})}/></Field>
      <Button tone="icon" aria-label="移除标准" disabled={criteria.length===1} onClick={()=>setCriteria(criteria.filter((_,n)=>i!==n))}><Trash2/></Button>
    </div>)}
    {mission&&<><small>修订标准将影响当前验收结果。请重新检查所有项目的任务映射。</small><Reason/></>}
  </ActionForm>
}
export const Reason=({initial=''}:{initial?:string})=><Field name="操作理由"><input name="reason" required defaultValue={initial}/></Field>

export function Control({system}:{system:View<'system'>}) {
  const stop=!system.data.paused
  return <ActionForm danger={stop} submit={stop?'确认全局暂停':'确认恢复调度'} build={d=>({
    type:'system.pause',expected_version:stop?null:system.version,payload:{paused:stop,reason:str(d,'reason')},
  })}>
    <p>{stop?'暂停会禁止所有项目的新领取和派发。已经发出的动作仍须单独核对。':'将按当前控制版本重新核对任务、授权和预算。已失效的运行票不会恢复。'}</p>
    <Reason initial={stop?'人工暂停，检查在途任务':'已核对控制状态，恢复调度'}/>
  </ActionForm>
}

type Active = View<'spaces'|'missions'|'projects'|'teams'|'agents'>
export function StateButtons({row}:{row:Active}) {
  const {open}=useApp()
  const {state}=row.data
  const isAgent=row.kind==='agents'
  const choices:Array<EntityState['state']>=state==='archived'?(isAgent?[]:['active']):
    [state==='paused'||state==='provisioning'?(isAgent?'ready':'active'):'paused','archived']
  return <>{choices.map(value=>{
    const text = value==='paused'?'暂停':value==='archived'?(row.kind==='teams'?'解散团队':'归档'):state==='archived'?'重新打开':'启用'
    const resource={kind:row.kind.slice(0,-1) as EntityState['resource']['kind'],id:row.id}
    return <Button key={value} onClick={()=>open(text,<ActionForm preview danger={value==='archived'} submit={'确认'+text}
      build={()=>({type:'entity.state',expected_version:row.version,payload:{resource,state:value} as EntityState})}>
      <p>{title(row)} · {label(state)} → {label(value)}</p><small>变更不授予新权限，也不会恢复已撤销的授权。</small>
    </ActionForm>)}>{text}</Button>
  })}</>
}

export function Steward({row}:{row:View<'teams'|'spaces'>}){
  const {model}=useApp()
  const items=model.all('agents').filter(a=>{
    if(a.data.state==='archived')return false
    if(row.kind==='teams')return row.data.members.some(m=>!m.left_at&&m.agent_id===a.id)
    const p=model.find('projects',a.data.home_project_id)
    return model.find('missions',p?.data.mission_id)?.data.space_id===row.id
  })
  return <ActionForm preview build={d=>({type:'scope.steward',expected_version:row.version,
    payload:{kind:row.kind==='teams'?'team':'space',scope_id:row.id,agent_id:str(d,'id')||null}})}>
    <Field name="负责人"><select name="id" defaultValue={row.data.steward_id??''}><Options placeholder="无负责人" items={items}/></select></Field>
  </ActionForm>
}

export function Member({row,agentId}:{row:View<'teams'>,agentId?:string}) {
  const {model}=useApp()
  const active=row.data.members.filter(m=>!m.left_at)
  const members=model.all('agents').filter(a=>a.data.home_project_id===row.data.project_id&&a.data.state!=='archived'&&!active.some(m=>m.agent_id===a.id))
  const removed=active.find(m=>m.agent_id===agentId)
  return <ActionForm preview submit={removed?'移出团队':'加入团队'} build={d=>({type:'team.member',expected_version:row.version,
    payload:{team_id:row.id,agent_id:agentId??str(d,'agent'),action:removed?'remove':'add',role:removed?.role??str(d,'role')}})}>
    {removed?<p>移出 {model.name('agents',agentId)}，其他团队的成员关系不变。</p>:<>
      <Field name="成员"><select name="agent" required size={Math.min(5,Math.max(2,members.length+1))}><Options items={members} placeholder="选择智能体"/></select></Field>
      <Field name="团队角色"><input name="role" required defaultValue="成员"/></Field>
    </>}
  </ActionForm>
}

const limits: Record<Exclude<keyof Limits,'can_spawn'>,string>={
  max_attempts:'最多执行轮数', max_iterations:'最多规划轮数', max_concurrency:'并发上限',
  timeout_seconds:'单次超时（秒）', max_children:'活跃子身份上限', max_depth:'派生深度',
  max_nodes:'图节点上限', max_resume_segments:'续段上限', max_auto_seconds:'累计时长（秒）',
}
export function AgentForm({row,seed}:{row?:View<'agents'>,seed?:AgentSpec}) {
  const {model,project}=useApp()
  const spec=seed??model.find('agent_specs',row?.data.current_spec_id)?.data.spec
  const caps=(key:CapabilityConfigure['kind'])=>model.all('capabilities').filter(x=>x.data.enabled&&x.data.kind===key&&x.data.mode==='simulated')
  const [temporary,setTemporary]=useState(spec?.kind==='ephemeral')
  const [runtime,setRuntime]=useState(spec?.runtime_id??caps('runtime')[0]?.id??'')
  if(model.find('capabilities',spec?.runtime_id)?.data.mode==='live')
    return <p>此规格使用真实运行时，不能在模拟表单中修订或复制。</p>
  const probe=model.find('capabilities',runtime)?.data.probe
  const restrict=spec?.limits??defaultLimits
  return <ActionForm preview submit={row?'保存新规格':'创建智能体'} build={d=>{
    const values={...restrict,can_spawn:!!d.get('can_spawn')}
    for(const k of Object.keys(limits) as (keyof typeof limits)[])values[k]=number(d,k)
    const project_id=row?.data.home_project_id??project?.id
    if(!project_id)throw new Error('请选择项目。')
    const next:AgentSpec={name:str(d,'name'),role:str(d,'role'),objective:str(d,'objective'),runtime_id:runtime,
      policy_id:str(d,'policy'),model_id:str(d,'model')||null,kind:temporary?'ephemeral':'persistent',
      ttl_seconds:temporary?number(d,'ttl'):null,limits:values,instructions:str(d,'instructions'),
      tool_ids:many(d,'tool'),skill_ids:many(d,'skill'),fallback_model_ids:many(d,'fallback'),context_scope_ids:row&&spec?spec.context_scope_ids:[project_id]}
    return row?{type:'agent.revise',expected_version:row.version,payload:{agent_id:row.id,spec:next}}:
      {type:'agent.create',expected_version:null,payload:{project_id,spec:next,allocations:[]}}
  }}>
    <Fields>
      <Field name="名称"><input name="name" required defaultValue={spec?.name}/></Field>
      <Field name="角色"><input name="role" required defaultValue={spec?.role}/></Field>
      <Field name="工作目标" wide><input name="objective" required defaultValue={spec?.objective}/></Field>
      <Field name="执行说明" wide><textarea name="instructions" required defaultValue={spec?.instructions}/></Field>
      <Field name="运行时" hint={probe?.available?'本地模拟探测可用':probe?.reason??'尚无可用探测'}>
        <select required value={runtime} onChange={e=>setRuntime(e.target.value)}><Options items={caps('runtime')}/></select></Field>
      <Field name="策略"><select name="policy" required defaultValue={spec?.policy_id}><Options items={caps('policy')}/></select></Field>
      <Field name="模型" hint="可选，确定性运行无需模型"><select name="model" defaultValue={spec?.model_id??''}>
        <Options items={caps('model')} placeholder="不使用模型"/></select></Field>
      <Field name="备用模型"><select multiple size={2} name="fallback" defaultValue={spec?.fallback_model_ids}><Options items={caps('model')}/></select></Field>
      <Field name="工具"><select multiple size={2} name="tool" defaultValue={spec?.tool_ids}><Options items={caps('tool')}/></select></Field>
      <Field name="技能"><select multiple size={2} name="skill" defaultValue={spec?.skill_ids}><Options items={caps('skill')}/></select></Field>
      <Field name="身份寿命"><select disabled={!!row} value={temporary?'short':'long'} onChange={e=>setTemporary(e.target.value==='short')}>
        <option value="long">长期</option><option value="short">临时</option></select></Field>
      {temporary&&<Field name="寿命（秒）"><input name="ttl" type="number" min={1} defaultValue={spec?.ttl_seconds??3600}/></Field>}
    </Fields>
    <details><summary>权限声明与资源限制</summary><Fields>
      <label className="check"><input type="checkbox" name="can_spawn" defaultChecked={restrict.can_spawn}/>可派生子身份</label>
      {(Object.keys(limits) as (keyof typeof limits)[]).map(k=><Field name={limits[k]} key={k}>
        <input name={k} type="number" min={['max_children','max_depth'].includes(k)?0:1} defaultValue={restrict[k]} required/></Field>)}
    </Fields></details>
    <small>规格不自动授予权限。实例仅读取所属项目的授权上下文，单次模型覆盖在任务编辑中指定。</small>
  </ActionForm>
}

export function MessageForm({reply}:{reply?:View<'messages'>}){
  const {model,project}=useApp()
  const [mode,setMode]=useState(reply?.data.recipient_id?'direct':'channel')
  const materials=[...model.within('artifacts',project?.id).filter(x=>x.data.available&&!x.data.stale),
    ...model.all('knowledge_versions').filter(x=>{
      const item=model.find('knowledge',x.data.item_id)
      return item?.data.project_id===project?.id&&item?.data.head_accepted_id===x.id
    }),...model.within('tasks',project?.id).filter(t=>!t.data.stale),...model.within('teams',project?.id)]
  return <ActionForm submit="发送消息" build={d=>{
    if(!project)throw new Error('请选择项目。')
    const shared={project_id:project.id,body:str(d,'body'),reply_to:reply?.id??null,
      refs:materials.filter(m=>many(d,'refs').includes(m.id)).map(refOf)}
    return {type:'message.send',expected_version:null,payload:mode==='direct'?
      {...shared,recipient_id:str(d,'agent'),channel:null}:{...shared,recipient_id:null,channel:str(d,'channel')}}
  }}>
    <Field name="消息类型"><select value={mode} onChange={e=>setMode(e.target.value)}>
      <option value="channel">项目频道</option><option value="direct">直接消息</option></select></Field>
    {mode==='direct'?<Field name="收件人"><select name="agent" required defaultValue={reply?.data.recipient_id??''}>
      <Options items={model.all('agents').filter(a=>a.data.home_project_id===project?.id&&a.data.state==='ready')} placeholder="选择智能体"/></select></Field>:
      <Field name="频道"><input name="channel" required defaultValue={reply?.data.channel??'project'}/></Field>}
    <Field name="正文"><textarea name="body" required/></Field>
    <Field name="版本引用"><select name="refs" multiple size={3}><Options items={materials} display={r=>title(r)+' · v'+r.version+' · '+short(r.id)}/></select></Field>
    <small>消息不会自动启动模型或增加权限。</small>
  </ActionForm>
}

const registry = {
  runtime:['deterministic.csv','deterministic.local','fake.runtime','simulator.batch7'],
  model:['fake.model','fake.fallback'], policy:['deterministic.review','human.review'],
  tool:['simulator.copy'], skill:['local.csv'], permission:['local.permissions'],
} satisfies Record<CapabilityConfigure['kind'],string[]>
export function Capability({row}:{row?:View<'capabilities'>}){
  const [kind,setKind]=useState<CapabilityConfigure['kind']>(row?.data.kind??'runtime')
  return <ActionForm preview build={d=>({type:'capability.configure',expected_version:row?.version??null,payload:{
    capability_id:row?.id??null,kind,alias:str(d,'alias'),mode:'simulated',config_ref:str(d,'config'),enabled:!!d.get('enabled'),
  }})}>
    <Field name="能力类别"><select disabled={!!row} value={kind} onChange={e=>setKind(e.target.value as typeof kind)}>
      {Object.keys(registry).map(key=><option key={key}>{key}</option>)}</select></Field>
    <Field name="别名"><input required name="alias" defaultValue={row?.data.alias} placeholder="det_csv"/></Field>
    <Field name="模拟配置" hint="修改既有能力时，请重新指定本版配置。">
      <select required key={kind} name="config"><option value="">请选择</option>{registry[kind].map(c=><option key={c}>{c}</option>)}</select></Field>
    <label className="check"><input name="enabled" type="checkbox" defaultChecked={row?.data.enabled??true}/>启用</label>
  </ActionForm>
}

function ScopeInput({initial,permanent=false}:{initial?:Scope,permanent?:boolean}){
  const {model,project}=useApp()
  const [kind,setKind]=useState<Scope['kind']>(initial?.kind??'project')
  return <Fields>
    <Field name="范围类型"><select disabled={permanent} name="kind" value={kind} onChange={e=>setKind(e.target.value as typeof kind)}>
      {Object.entries(scopeLabels).map(([k,l])=><option key={k} value={k}>{l}</option>)}</select></Field>
    <Field name="适用范围"><select name="scope" disabled={permanent} required key={kind} defaultValue={initial?.id??project?.id}>
      {kind==='global'?<option value={model.control?.data.global_scope_id}>所有项目</option>:
        <Options items={model.all(`${kind}s`)}/>}</select></Field>
  </Fields>
}
const units:MoneyCap['unit'][]=['calls','seconds','micro_usd','tokens']
export function Budget({row}:{row?:View<'budgets'>}) {
  const {model}=useApp()
  return <ActionForm preview build={d=>({type:'budget.configure',expected_version:row?.version??null,payload:{
    account_id:row?.id??null,scope:row?.data.scope??{kind:str(d,'kind') as Scope['kind'],id:str(d,'scope')},
    mode:'simulated',unit:row?.data.unit??str(d,'unit') as MoneyCap['unit'],limit_amount:number(d,'limit'),
    parent_id:row?row.data.parent_id:str(d,'parent')||null,
  }})}>
    {model.control?.data.phase==='M2'&&<small>此表单仅配置模拟额度。</small>}
    <ScopeInput initial={row?.data.scope} permanent={!!row}/>
    <Fields>
      <Field name="计量单位"><select name="unit" defaultValue={row?.data.unit} disabled={!!row}>{units.map(x=><option key={x}>{x}</option>)}</select></Field>
      <Field name="模拟上限"><input name="limit" type="number" min={0} required defaultValue={row?.data.limit_amount??10}/></Field>
      <Field name="上级账户" wide><select name="parent" defaultValue={row?.data.parent_id??''} disabled={!!row}>
        <Options items={model.all('budgets').filter(x=>x.data.mode==='simulated')} placeholder="全局账户无上级"
          display={x=>title(x)+' · '+short(x.id)}/></select></Field>
    </Fields>
  </ActionForm>
}

type Granted = Extract<GrantConfigure,{action:'grant'}>
type Permission = Granted['actions'][number]
const regular:Permission[]=['agent.create','team.create','team.member','graph.revise','task.delegate','message.send',
  'message.read','knowledge.propose','knowledge.read','artifact.read','artifact.upload','context.read']
export function Grant({row,agent}:{row?:View<'grants'>,agent?:string}) {
  const {model,project}=useApp()
  const caps=model.all('capabilities').filter(c=>c.data.enabled&&c.data.mode==='simulated')
  const [cap,setCap]=useState(row?.data.capability_id??'')
  const kind=caps.find(c=>c.id===cap)?.data.kind
  const options:Permission[]=kind==='model'?['model.invoke']:kind==='tool'?['tool.invoke']:kind==='runtime'?['runtime.execute',...regular]:kind==='permission'||kind==='policy'?regular:[]
  return <ActionForm preview build={d=>({type:'grant.configure',expected_version:row?.version??null,payload:{
    action:'grant',grant_id:row?.id??null,scope:row?.data.scope??{kind:str(d,'kind') as Scope['kind'],id:str(d,'scope')},
    principal_id:row?.data.principal_id??str(d,'agent'),capability_id:cap,actions:many(d,'action') as Permission[],
    expires_at:utc(str(d,'expires')),
  }})}>
    <ScopeInput initial={row?.data.scope} permanent={!!row}/>
    <Fields>
      <Field name="被授权身份"><select required disabled={!!row} name="agent" defaultValue={row?.data.principal_id??agent}>
        <Options items={model.all('agents').filter(a=>row?a.id===row.data.principal_id:a.data.home_project_id===project?.id)}/></select></Field>
      <Field name="能力"><select required disabled={!!row} value={cap} onChange={e=>setCap(e.target.value)}>
        <Options items={caps.filter(c=>c.data.kind!=='skill')} placeholder="请选择"/></select></Field>
    </Fields>
    <fieldset key={cap} className="mapping"><legend>允许的操作</legend>
      {options.map(a=><label key={a} className="check"><input type="checkbox" name="action" value={a} defaultChecked={row?.data.actions.includes(a)}/>{a}</label>)}
    </fieldset>
    <Field name="到期时间（可选）"><input name="expires" type="datetime-local" defaultValue={localDate(row?.data.expires_at)}/></Field>
  </ActionForm>
}

export function Worker() {
  const {model,project}=useApp()
  return <ActionForm submit="登记执行器" build={d=>({type:'worker.register',expected_version:null,payload:{
    name:str(d,'name'),project_ids:many(d,'projects'),runtime_ids:many(d,'runtimes'),expires_at:utc(str(d,'until'))!,
  }})}>
    <Field name="名称"><input required name="name"/></Field>
    <Field name="授权项目"><select required name="projects" multiple defaultValue={project?[project.id]:[]}><Options items={model.all('projects')}/></select></Field>
    <Field name="允许运行时"><select required name="runtimes" multiple><Options items={model.all('capabilities').filter(c=>c.data.kind==='runtime'&&c.data.enabled&&c.data.mode==='simulated')}/></select></Field>
    <Field name="到期时间"><input type="datetime-local" name="until" required defaultValue={localDate(new Date(Date.now()+7*86400000).toISOString())}/></Field>
    <small>登记完成后，在本机独立引导业务执行器。页面不会展示或存储运行凭据。</small>
  </ActionForm>
}

export function WithReason({build,verb,initial}:{build:(reason:string)=>Command,verb:string,initial?:string}) {
  return <ActionForm danger submit={verb} build={d=>build(str(d,'reason'))}><Reason initial={initial}/></ActionForm>
}
