import { useState } from 'react'
import { BookOpen, Boxes, CalendarClock, Cpu, FolderKanban, Users, Zap } from 'lucide-react'
import type { Resource, ScheduleCreate, View } from './contract.generated'
import { ActionForm, Button, Field, Pill, Section, str, useApp } from './ui'
import { label, short, title } from './model'

function Cluster({project}:{project:View<'projects'>}) {
  const {model,focus,inspect}=useApp()
  const agents=model.all('agents').filter(a=>a.data.home_project_id===project.id)
  const knowledge=model.within('knowledge',project.id)
  const skills=new Set(agents.flatMap(a=>model.find('agent_specs',a.data.current_spec_id)?.data.spec.skill_ids??[]))
  const tags:Resource[]=[...knowledge,...model.all('capabilities').filter(c=>skills.has(c.id))]
  const rows=Math.max(agents.length,tags.length,1)
  const y=(i:number,n:number)=>100*(i+.5)/n
  return <div className="cluster" style={{minHeight:Math.max(206,94*rows)}}>
    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" className="wires">
      {agents.map((a,i)=><path key={a.id} d={`M18 ${y(i,agents.length)} C34 ${y(i,agents.length)} 32 50 50 50`}/>)}
      {tags.map((a,i)=><path key={a.id} d={`M50 50 C68 50 66 ${y(i,tags.length)} 82 ${y(i,tags.length)}`}/>)}
    </svg>
    <div className="node-list">{agents.map(a=><button key={a.id} className="orb" onClick={()=>inspect(a)} title={a.data.name+' · '+label(a.data.state)}>
      <b>{a.data.name.slice(0,1)}</b><span>{a.data.name}</span></button>)}</div>
    <button className="project-node" onClick={()=>{focus(project.id);inspect(project)}}><FolderKanban/><strong>{title(project)}</strong><small>{label(project.data.state)}</small></button>
    <div className="node-list">{tags.map((t,i)=><button key={t.id} onClick={()=>inspect(t)} className="tag-node">
      {t.kind==='knowledge'?<><BookOpen/>知识 · v{t.data.accepted_revision||'待核'}</>:<><Zap/>{title(t)}</>}<small> {i+1}</small></button>)}</div>
  </div>
}
export function Panorama(){
  const {model,go}=useApp()
  const projects=model.all('projects')
  const runs=model.all('runs')
  const active=new Set(runs.filter(r=>r.data.state==='running'&&r.data.agent_id).map(r=>r.data.agent_id))
  const tokens=runs.flatMap(r=>r.data.usage.filter(u=>u.unit==='tokens'))
  const total=tokens.length&&tokens.every(t=>t.amount!==null)?tokens.reduce((n,t)=>n+t.amount!,0).toLocaleString():'未计量'
  return <>
    <section className="panel cosmos" aria-label="全局协作图">
      <header className="section-head"><h2>全局协作图</h2><small>全部可见项目 · 按成员归属、项目知识和规格技能关联</small></header>
      <div className="starfield" tabIndex={0}>
        {projects.map(p=><Cluster key={p.id} project={p}/>)}
        {!projects.length&&<div className="empty"><Boxes/>创建首个项目后，可在这里查看成员与知识关联。</div>}
      </div>
    </section>
    <div className="totals">
      <button onClick={()=>go('空间')}><FolderKanban/>项目<b>{projects.length}</b><small>当前可见</small></button>
      <div><Cpu/>Token<b>{total}</b><small>历史已报用量</small></div>
      <button onClick={()=>go('智能体')}><Users/>执行中 Agent<b>{active.size}</b><small>按身份去重</small></button>
    </div>
  </>
}

function Rule({rule}:{rule?:View<'schedules'>}){
  const {model,project}=useApp()
  if(!project)return null
  const graph=model.graph(project)
  const tasks=model.within('tasks',project.id).filter(t=>t.data.state==='succeeded'&&!t.data.stale&&!t.data.required_tool_ids.length&&graph?.nodes.includes(t.id)
    &&!graph.edges.some(e=>[e.from_task_id,e.to_task_id].includes(t.id))&&!graph.mappings.some(m=>m.targets.some(a=>a.task_id===t.id))
    &&!model.all('occurrences').some(o=>o.data.task_id===t.id))
  return <ActionForm submit={rule?'确认修订':'登记计划'} build={d=>{
    const t=tasks.find(t=>t.id===str(d,'template'))
    if(!t)throw Error('请选择当前有效的独立任务')
    const payload:ScheduleCreate={project_id:project.id,template_task_id:t.id,template_version:t.version,timezone:str(d,'zone'),cron:str(d,'cron'),
      misfire_policy:str(d,'mode')==='skip'?'skip':'coalesce',enabled:d.has('enabled')}
    return rule?{type:'schedule.revise',expected_version:rule.version,payload:{...payload,schedule_id:rule.id}}:{type:'schedule.create',expected_version:null,payload}
  }}>
    <Field name="独立任务模板"><select required name="template" defaultValue={rule?.data.template_task_id}>
      {!tasks.length&&<option value="">暂无已通过且无依赖、无验收映射的独立任务</option>}
      {tasks.map(t=><option key={t.id} value={t.id}>{title(t)} · v{t.version}</option>)}</select></Field>
    <Field name="Cron 表达式"><input required name="cron" defaultValue={rule?.data.cron??'0 10 * * *'}/></Field>
    <Field name="IANA 时区"><input required name="zone" defaultValue={rule?.data.timezone??'Asia/Shanghai'}/></Field>
    <Field name="错过时"><select name="mode" defaultValue={rule?.data.misfire_policy??'coalesce'}><option value="coalesce">合并到最近一次</option><option value="skip">跳过早于当前分钟的时点</option></select></Field>
    <label><input type="checkbox" name="enabled" defaultChecked={rule?.data.enabled??true}/> 启用计划</label>
    <small>从下一分钟起生效。到期后追加任务，仍需重新准入、预留和验收。</small>
  </ActionForm>
}
const sources:Record<string,string>={weather:'天气',health:'健康',mail:'邮件',mail_client:'邮件客户端',calendar:'日历',lms:'课程平台',projects:'项目',risks:'七日风险',papers:'论文',news:'新信息'}
export function Operations(){
  const {model,project,open,inspect}=useApp()
  const launcher=model.control?.data.m4?'scripts/m4':'scripts/m3'
  const rules=model.all('schedules').filter(r=>r.data.project_id===project?.id)
  const status=Object.fromEntries(model.health?.data.alerts.filter(x=>x.startsWith('M3|')).map(x=>x.split('|').slice(1))??[])
  return <>
    <Section title="定时计划" action={<Button tone="primary" disabled={!project} onClick={()=>open('新建计划',<Rule/>)}><CalendarClock/>新建计划</Button>}>
      {!rules.length&&<small>当前项目暂无计划</small>}
      {rules.map(r=><div key={r.id} className="stack">
        <div className="split"><strong>{model.name('tasks',r.data.template_task_id)} · v{r.data.template_version}</strong><Pill state={r.data.enabled?'active':'paused'}/></div>
        <div>{r.data.cron} · {r.data.timezone} · {r.data.misfire_policy==='skip'?'跳过':'合并'} · 下次 UTC {r.data.next_at??'—'}</div>
        <div className="actions"><Button onClick={()=>open('修订计划',<Rule rule={r}/>)}>修订计划</Button>
          <Button onClick={()=>open('变更计划状态',<ActionForm build={d=>({type:'schedule.state',expected_version:r.version,payload:{schedule_id:r.id,enabled:!r.data.enabled,reason:str(d,'reason')}})}>
            <Field name="变更原因"><input name="reason" required/></Field><small>重新启用从当前时刻之后计算，停用期间不补跑。</small>
          </ActionForm>)}>{r.data.enabled?'停用计划':'重新启用'}</Button></div>
        <details><summary>发生记录 · {short(r.id)}</summary>
          {model.all('occurrences').filter(o=>o.data.schedule_id===r.id).reverse().map(o=><p key={o.id}>r{o.data.schedule_revision} · {o.data.scheduled_at} {o.data.covered_until&&'至 '+o.data.covered_until} · {o.data.state==='skipped'?'已跳过':o.data.state==='coalesced'?'已合并':'已建任务'}
            {o.data.task_id&&<Button onClick={()=>inspect(model.find('tasks',o.data.task_id))}>查看任务</Button>}</p>)}
        </details>
      </div>)}
    </Section>
    <Section title="影子简报" action={<Pill>{status.send==='disabled'?'发送已禁用':'发送状态未知'}</Pill>}>
      <p>每日 10:00 · Asia/Shanghai · {status.draft==='pending'?'等待首次生成':status.draft??'未同步'} {status.recovery==='hold'&&'· 恢复隔离中'}</p>
      <div className="actions">{Object.entries(sources).map(([key,name])=><Pill key={key}>{name} · {status[key]==='available'?'本地已采集':status[key]==='denied'?'未授权':'待采集'}</Pill>)}</div>
      <small>当前选择策略 {status.policy??'未知'}。在已配对的本机终端执行 {launcher} brief 查看草稿，{launcher} replay v2 离线回放，{launcher} policy v1 回退。</small>
    </Section>
  </>
}

export function Appearance(){
  const defaults={brand:'#81e4c6',accent:'#69e3bc',base:'#0f1116'}
  const [colors,update]=useState(()=>Object.fromEntries(Object.entries(defaults).map(([k,v])=>[k,document.documentElement.style.getPropertyValue('--'+k)||v])))
  const change=(values:Record<string,string>)=>{
    for(const [key,color] of Object.entries(values))document.documentElement.style.setProperty('--'+key,color)
    update(values)
  }
  return <Section title="外观 · 本次会话" action={<Button onClick={()=>change(defaults)}>恢复配色</Button>}>
    <div className="actions">{Object.entries({brand:'品牌',accent:'操作',base:'背景'}).map(([key,name])=>
      <label key={key}>{name}<input type="color" value={colors[key]} onChange={e=>change({...colors,[key]:e.target.value})}/></label>)}</div>
  </Section>
}
