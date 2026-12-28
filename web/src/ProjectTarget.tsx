import type {IntakeDraft as Draft, View} from './contract.generated'
import {label, short, type Model} from './model'
import {Button, Field, useApp} from './ui'

type Project=View<'projects'>
type Target=NonNullable<Draft['target']>
type Props={doc:Draft,patch:(change:Partial<Draft>)=>void}

export function destination(model:Model,p:Project,previous?:Target):Target|undefined{
  const mission=model.find('missions',p.data.mission_id)
  const graph=model.graph(p)
  if(!mission||!graph||graph.criteria_version!==mission.data.criteria_version||
    p.data.state!=='active'||mission.data.state!=='active'||
    model.find('spaces',mission.data.space_id)?.data.state!=='active')return
  const prior=model.all('applications').filter(a=>a.data.project_id===p.id)
    .sort((a,b)=>b.data.graph_revision-a.data.graph_revision)[0]
  const identity=prior&&model.find('participations',prior.data.agent_id)
  return {project_id:p.id,mission_id:mission.id,project_version:p.version,graph_revision:p.data.graph_revision,
    criteria_version:mission.data.criteria_version,
    executor_id:previous?previous.executor_id:identity?.data.state==='active'?identity.data.identity_id:null,
    after_task_ids:previous?.after_task_ids??[],mappings:previous?.mappings??[]}
}

export function projectTitle(model:Model,p:Project){
  const mission=model.find('missions',p.data.mission_id)
  return model.name('spaces',mission?.data.space_id)+' › '+p.data.name+' · '+short(p.id)+' · 图 v'+p.data.graph_revision
}
export function drifted(model:Model,t?:Target){
  if(!t)return false
  const p=model.find('projects',t.project_id)
  const latest=p&&destination(model,p)
  return !latest||t.project_version!==latest.project_version||t.graph_revision!==latest.graph_revision||
    t.criteria_version!==latest.criteria_version||t.mission_id!==latest.mission_id
}

export function Destination({doc:d,patch}:Props){
  const {model}=useApp()
  const t=d.target!
  const p=model.find('projects',t.project_id)
  const m=model.find('missions',t.mission_id)
  const graph=model.graph(p)
  const fresh=p&&destination(model,p,t)
  const stale=drifted(model,t)
  const tasks=graph?.nodes.map(id=>model.find('tasks',id)).filter(x=>!!x)??[]
  const selectable=tasks.filter(r=>!r.data.stale&&!['failed','cancelled'].includes(r.data.state))
  const people=model.all('participations').filter(row=>row.data.state==='active'&&row.data.project_id===t.project_id)
  return <section className="target-box" aria-label="追加项目">
    <div className="split"><strong>{d.project_name}</strong><code>图 v{t.graph_revision}</code></div>
    <small>{model.name('spaces',d.space_id)} · {short(t.project_id)} · 已有 {tasks.length} 项任务</small>
    <p>本次只追加任务。项目名称、原目标和旧任务内容仅在本机展示。</p>
    <details><summary>核对项目与目标</summary><code>{t.project_id}</code>
      <p>{m?.data.objective}</p>
      {m?.data.acceptance.map(c=><p key={c.key}>{c.key} · {c.text}</p>)}
    </details>
    {stale&&<div className="notice warning">
      {fresh&&p&&m?<><span>项目已更新到图 v{fresh.graph_revision}。更新基线会清空旧任务依赖与目标映射，需重新选择。</span>
        <Button onClick={()=>patch({target:{...fresh,after_task_ids:[],mappings:[]},project_name:p.data.name,space_id:m.data.space_id})}>采用最新项目基线</Button></>
      :'该项目或任务图已不可用。请核对项目状态。'}
    </div>}
    {!!tasks.length&&<details className="prior-tasks">
      <summary>依赖已有任务 · 已选 {t.after_task_ids.length}</summary>
      <small>本批没有其他前置条件的任务，会等所选任务通过验收后再运行。最多 16 项。</small>
      {tasks.map(r=>{
        const checked=t.after_task_ids.includes(r.id)
        return <label className="check" key={r.id}>
          <input type="checkbox" checked={checked} disabled={stale||!selectable.includes(r)||!checked&&t.after_task_ids.length>=16}
            onChange={()=>patch({target:{...t,after_task_ids:checked?t.after_task_ids.filter(id=>id!==r.id):[...t.after_task_ids,r.id]}})}/>
          <span>{r.data.objective} <small>{label(r.data.stale?'stale':r.data.state)} · {short(r.id)}</small></span>
        </label>
      })}
    </details>}
    {!d.orchestration&&<Field name="追加任务执行人" hint="只使用本项目的受限本地身份。不会沿用模型、工具或其他项目权限。">
      <select value={t.executor_id??''} onChange={e=>{
        const id=e.target.value||null
        patch({target:{...t,executor_id:id},tasks:d.tasks.map(task=>({...task,assignee_id:id}))})
      }}>
        <option value="">批准时新建受限本地身份</option>
        {t.executor_id&&!people.some(i=>i.data.identity_id===t.executor_id)&&<option value={t.executor_id} disabled>原执行身份已不可用，请重新选择</option>}
        {people.map(row=><option key={row.id} value={row.data.identity_id}>
          {model.name('identities',row.data.identity_id)} · {short(row.data.agent_id)}
        </option>)}
      </select>
    </Field>}
  </section>
}

export function MissionLinks({doc:d,patch,task}:{task:string}&Props){
  const {model}=useApp()
  const t=d.target!
  const mission=model.find('missions',t.mission_id)
  return <details className="prior-tasks"><summary>关联原目标标准 · 已选 {t.mappings.filter(m=>m.task_key===task).length}</summary>
    <small>可选。勾选后原目标的这项标准还需要当前任务通过，原有验收证据会保留。</small>
    {mission?.data.acceptance.map(c=>{
      const found=t.mappings.find(a=>a.task_key===task&&a.criterion_key===c.key)
      return <label className="check" key={c.key}>
        <input type="checkbox" disabled={drifted(model,t)||!found&&t.mappings.length>=100} checked={!!found}
          onChange={()=>patch({target:{...t,mappings:found?t.mappings.filter(a=>a!==found):[...t.mappings,{task_key:task,criterion_key:c.key}]}})}/>
        {c.key} · {c.text}
      </label>
    })}
  </details>
}

export function TargetSummary({target:t}:{target:Target}){
  const {model}=useApp()
  const m=model.find('missions',t.mission_id)
  return <section className="target-box">
    <div className="split"><b>向已有项目追加</b><code>图 v{t.graph_revision} → v{t.graph_revision+1}</code></div>
    <small>项目 ID · {t.project_id}</small>
    <small>原目标标准 v{t.criteria_version} · {m?.data.objective}</small>
    {t.after_task_ids.length?<div><h3>新增起点依赖</h3>
      {t.after_task_ids.map(id=><p key={id}>{model.name('tasks',id)} · {short(id)}</p>)}
    </div>:<p>这批任务不等待已有任务。</p>}
    {t.mappings.length?<div><h3>新增原目标验收要求</h3>
      {t.mappings.map(({task_key:k,criterion_key:c})=><p key={k+'-'+c}>{k} → {c} · {m?.data.criteria_version===t.criteria_version?m.data.acceptance.find(v=>v.key===c)?.text:'原标准已更新'}</p>)}
    </div>:<p>本批任务单独验收，原目标标准和责任映射保持不变。</p>}
  </section>
}
