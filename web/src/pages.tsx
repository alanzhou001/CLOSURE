import { useEffect, useState } from 'react'
import { ArrowRight, CheckCircle2, ChevronRight, CircleDot, ClipboardCheck, Database, FileUp, FlaskConical, FolderPlus, Layers3, ListTodo, MessageSquare, Plus, Workflow } from 'lucide-react'
import type { ReactNode } from 'react'
import { Button, Empty, Entries, Entry, Info, Pill, Section, Stack, useApp } from './ui'
import { AgentForm, Budget, Capability, Grant, MessageForm, MissionForm, Named, Worker } from './forms'
import { Diagram, GraphEditor, TeamDiagram, linksOf, detailedVertex } from './graph'
import { ImportFile } from './evidence'
import { RecentChats } from './Chat'
import { Connections } from './Connections'
import { Launch, IntakeBoard } from './Intakes'
import { Collaboration } from './Collaboration'
import { Directory } from './Directory'
import { Setup } from './setup'
import { date, label, names, resourceState, short, title } from './model'
import type { Resource, View } from './contract.generated'

export function Heading({name,note,children}:{name:string,note?:string,children?:ReactNode}){
  return <header className="heading"><div><h1>{name}</h1>{note&&<p>{note}</p>}</div><div className="actions">{children}</div></header>
}

function Tabs({tabs,active,onChange}:{tabs:readonly string[],active:string,onChange:(n:string)=>void}){
  return <div className="tabs">{tabs.map(t=><button type="button" key={t} onClick={()=>onChange(t)} aria-pressed={t===active}>{t}</button>)}</div>
}

function EditGraph(){
  const {project,mission,model,open}=useApp()
  if(!project||!mission)return null
  const graph=model.graph(project)
  return <Button tone="primary" disabled={project.data.state!=='active'} onClick={()=>open('编辑任务图',
    <GraphEditor project={project} mission={mission} graph={graph}/>,true)}><Workflow/>编辑任务图</Button>
}
function NewSpace(){
  const {open}=useApp()
  return <Button onClick={()=>open('新建空间',<Named kind="space"/>)}><FolderPlus/>新建空间</Button>
}
function NewMission(){
  const {model,mission,open}=useApp()
  if(!model.all('spaces').length)return null
  return <Button onClick={()=>open('新建目标',<MissionForm space={mission?.data.space_id}/>)}><Plus/>新建目标</Button>
}
function Upload(){
  const {open,project}=useApp()
  return <Button tone="primary" disabled={!project} onClick={()=>open('导入材料',<ImportFile/>)}><FileUp/>导入材料</Button>
}
function useProject(){
  const {model,project}=useApp()
  const graph=model.graph(project)
  const history=model.within('tasks',project?.id)
  const ids=new Set(history.map(t=>t.id))
  const current=history.filter(t=>graph?.nodes.includes(t.id))
  const runs=model.all('runs').filter(r=>ids.has(r.data.task_id))
  const runIds=new Set(runs.map(r=>r.id))
  const reviews=model.all('reviews').filter(r=>ids.has(r.data.request.task_id))
  const materials=model.within('artifacts',project?.id)
  return {history,current,graph,runs,reviews,materials,ids,runIds}
}

function MissionProgress() {
  const {mission,inspect,model,project}=useApp()
  if(!mission)return null
  const m=mission.data
  const n=m.accepted_keys.length,total=m.acceptance.length
  const graph=model.graph(project)
  return <Section title="当前目标" action={<Button tone="quiet" onClick={()=>inspect(mission)}>查看标准<ChevronRight/></Button>}>
    <div className="progress-title"><div><h3>{m.objective}</h3><small>版本 v{m.criteria_version} · {m.deadline?'截止 '+date(m.deadline):'未设截止时间'}</small></div>
      <div className="fraction"><b>{n}</b>/{total}<small>已验收</small></div></div>
    <progress value={n} max={total} aria-label="验收进度"/>
    <div className="criteria">{m.acceptance.map(c=>{
      const pass=m.accepted_keys.includes(c.key)
      const mapping=graph?.criteria_version===m.criteria_version
        ?graph.mappings.find(x=>x.criterion_key===c.key):undefined
      return <div key={c.key}><div>{pass?<CheckCircle2 className="green"/>:<CircleDot/>}<strong>{c.text}</strong></div>
        <small>{pass?'已通过':m.unmapped_keys.includes(c.key)?'验收定义待补':'待验收'}</small>
        {mapping?.targets.map(t=>{
          const item=model.find('tasks',t.task_id)
          return item?<button className="link" key={t.task_id} onClick={()=>inspect(item)}>{title(item)}</button>:null
        })}</div>
    })}</div>
    {project?.data.stop_reason && <div className="notice error">{project.data.stop_reason}</div>}
  </Section>
}

function Accounts({items}:{items: View<'budgets'>[]}) {
  const {inspect}=useApp()
  return <>
    {!items.length&&<Empty>尚未设置预算</Empty>}
    {items.map(({id,data:b,...rest})=>{
      const free=b.frozen?0:Math.max(0,b.limit_amount-b.settled-b.reserved-b.earmarked)
      return <button key={id} type="button" className="account" onClick={()=>inspect({id,data:b,...rest})}>
        <div className="split"><strong>{title({id,data:b,...rest})}</strong><Pill>{b.mode==='simulated'?'模拟':'真实'}</Pill></div>
        <div className="amount"><b>{b.settled}</b><span>/ {b.limit_amount} {b.unit}</span></div>
        <div className="meter"><i style={{width:Math.min(100,b.settled/Math.max(1,b.limit_amount)*100)+'%'}}/>
          <i style={{width:Math.min(100,b.reserved/Math.max(1,b.limit_amount)*100)+'%'}}/></div>
        <div className="balance"><span>可用 {free}</span><span>预留 {b.reserved}</span><span>未结 {b.unsettled}</span></div>
        {(b.frozen||b.excess>0)&&<Pill state="blocked">已冻结 · 超额 {b.excess}</Pill>}
      </button>
    })}
  </>
}

function Health(){
  const {model,session,inspect}=useApp()
  const h=model.health
  return <Section title="本机状态" action={h&&<Button tone="icon" aria-label="系统健康详情" onClick={()=>inspect(h)}><Database/></Button>}>
    <Info rows={[
      ['数据库', h?.data.db_ready?'已就绪':'未就绪'],
      ['可用执行器',h?.data.worker_count??'未知'],
      ['磁盘可用',h?(h.data.disk_free_bytes/1024**3).toFixed(1)+' GB':'—'],
      ['投递延迟',h?h.data.outbox_lag_seconds+' 秒':'—'],
      ['控制版本',model.control?'v'+model.control.version:'—'],
      ['事件游标','#'+session.cursor],
    ]}/>
    {h?.data.alerts.filter(item=>!/^M[23]\|/.test(item)).map(item=><p className="muted" key={item}>{item==='no active workers'?'暂无在线执行器，请在本机完成引导。':item}</p>)}
  </Section>
}
import { Appearance, Operations, Panorama } from './m3'
export function Home(){
  const {open,project,model,session,inspect,go}=useApp()
  const {current,history,runs,reviews}=useProject()
  const active=runs.filter(r=>['running','queued'].includes(r.data.state))
  const pending=[...model.all('approvals').filter(x=>x.data.status==='pending'),...reviews.filter(x=>x.data.status==='pending'&&x.data.reviewer_kind==='human')]
  const unresolved=[...model.all('reconciliations').filter(x=>x.data.unresolved>0),...model.all('reservations').filter(x=>x.data.state==='unknown')]
  const stale=history.filter(x=>x.data.stale)
  const attention=[...pending,...unresolved,...current.filter(x=>x.data.state==='blocked')]
  const accounts=model.all('budgets').filter(x=>x.data.scope.kind==='global'||x.data.scope.id===project?.id)
  const [filter,setFilter]=useState('需要处理')
  const groups:Record<string,Resource[]>={'需要处理':attention,'执行中':active,'已失效':stale}
  const worker=model.all('workers').find(w=>project&&w.data.project_ids.includes(project.id)&&w.data.enabled)
  const m2=['M2','M3'].includes(model.control?.data.phase??'')
  const launch=()=>open(m2?'配置本地模拟复现':'配置科研复现',<Setup/>)
  return <>
    {model.control?.data.m4&&<><Collaboration actions={<><Launch primary/><Button onClick={()=>go('设置')}>模型连接<ChevronRight/></Button></>}/><IntakeBoard/></>}
    <Heading name="工作概览" note={project?.data.name??'你的本地工作区'}>
      {m2&&!model.control?.data.m4&&<Button onClick={()=>go('设置')}>接入与试点<ChevronRight/></Button>}
      {project&&<Button onClick={launch}><FlaskConical/>{m2?'本地模拟复现':'科研复现'}</Button>}<NewSpace/><NewMission/>
    </Heading>
    {model.control?.data.m4&&<Directory home/>}
    {model.control?.data.phase==='M3'&&!model.control.data.m4&&<Panorama/>}
    {!project&&model.control?.data.m4?<RecentChats/>:!project?<div className="welcome">
      <div className="hero-emblem"><Workflow/></div>
      <div><span className="eyebrow">LOCAL WORKSPACE</span><h2>从一个可验证的目标开始</h2>
        <p>新建空间和目标，或用本地 CSV 复现一次计算。你可以逐项检查输入、执行与验收记录。</p></div>
      <Button tone="primary" onClick={launch}>{m2?'配置本地模拟复现':'配置科研复现'}<ArrowRight/></Button>
    </div>:<div className="stats">
      {([['执行中',active.length,Workflow],['待决定',pending.length,ClipboardCheck],['待核对',unresolved.length,ListTodo],['已失效',stale.length,Layers3]] as const).map(([text,n,Icon])=>
        <button key={text} type="button" onClick={()=>setFilter(text in groups?text:'需要处理')}>
          <div><Icon/>{text}</div><b>{n}</b>
        </button>)}
    </div>}
    <div className="columns">
      <Stack>
        {project&&model.control?.data.m4&&<RecentChats/>}
        {project&&<MissionProgress/>}
        {project&&!current.length&&<Section title="下一步" action={<EditGraph/>}>
          <p>导入 CSV，提出知识版本。独立核验后即可固定输入，编辑并提交任务图。</p>
          <div className="actions"><Upload/><Button onClick={()=>go('知识')}>查看知识</Button></div>
          {worker&&<details><summary>本地执行器引导</summary>
            <p>在同一本地实例先为 CLI 单独配对。只需引导一次，凭据保留在本机私有目录。</p>
            <pre>{'python -m closure issue | python -m closure pair\npython -m closure attach '+worker.id}</pre>
          </details>}
          <small>在本机运行 <code>python -m closure tick --until-idle</code>，或使用服务自动调度模式。</small>
        </Section>}
        {project&&<Section title="工作队列" compact action={<Tabs tabs={Object.keys(groups)} active={filter} onChange={setFilter}/>}>
          <Entries items={groups[filter]} empty="此队列目前为空"/>
        </Section>}
        <Section title="最近事件" compact action={<span className="mono">#{session.cursor}</span>}>
          {session.events.length?session.events.slice(0,8).map(e=>{
            const row=model.resolve(e.subject)
            return <button key={e.event_id} className="entry" disabled={!row} onClick={()=>inspect(row)}>
              <span className="entry-body"><strong>{row?title(row):short(e.subject.id)}</strong><small>#{e.seq} · {e.type}</small></span>
              <small>{date(e.ts)}</small></button>
          }):<Empty>连接后发生的事件会显示在这里</Empty>}
        </Section>
      </Stack>
      <Stack>{project&&<Section title="调用预算" action={<Button tone="quiet" onClick={()=>go('设置')}>管理<ChevronRight/></Button>}><Accounts items={accounts}/></Section>}
        <Health/>{!project&&<Section title="已有空间" compact><Entries items={model.all('spaces')} empty="还未建立空间"/></Section>}
      </Stack>
    </div>
  </>
}

export function Spaces() {
  const {model,mission,project,open,inspect}=useApp()
  const {current,graph,ids}=useProject()
  const [tab,setTab]=useState('任务图')
  const team=tab==='团队图'
  const links=linksOf(graph)
  const delegations=model.all('delegations').filter(x=>ids.has(x.data.parent_task_id))
  for(const d of delegations) {
    const parent=d.data.parent_task_id,child=d.data.child_task_id,resume=d.data.resume_task_id
    for(const [source,target,kind] of [[parent,child,'委派'],[child,resume,'唤醒']]){
      if(!graph?.nodes.includes(source)||!graph.nodes.includes(target))continue
      const existing=links.find(l=>l.source===source&&l.target===target)
      if(existing)existing.kind=kind
      else links.push({source,target,kind})
    }
  }
  return <>
    <Heading name="空间" note={project?.data.name}>{model.control?.data.m4&&<Launch initial={{space:mission?.data.space_id}}/>}<NewSpace/><NewMission/>{project&&<EditGraph/>}</Heading>
    {project&&<Section title={team?'团队与协作':`任务依赖 · r${project.data.graph_revision}`}
      action={<Tabs tabs={['任务图','团队图']} active={tab} onChange={setTab}/>}>
      {team?<TeamDiagram/>:<Diagram items={current.map(t=>detailedVertex(t,model))} links={links} select={id=>inspect(model.find('tasks',id))}/>}
      <div className="split"><small>{team?'团队归属、派生与消息用带标签的边标明。':'箭头指向后继任务。用下方列表与编辑器完成键盘操作。'}</small>
        {team?<div className="actions"><Button onClick={()=>open('新建团队',<Named kind="team" parent={project.id}/>)}><Plus/>新建团队</Button>
          <Button onClick={()=>open('新消息',<MessageForm/>)}><MessageSquare/>新消息</Button></div>:
          <Button onClick={()=>mission&&open('修订目标与标准',<MissionForm mission={mission}/>)}>修订标准</Button>}</div>
      <Entries items={team?model.within('teams',project.id):current} empty={team?'还没有团队':'还没有任务'}/>
      {!team&&!!links.length&&<details><summary>依赖列表</summary>{links.map(e=><p key={e.source+e.target}>
        {model.name('tasks',e.source)} → {model.name('tasks',e.target)}</p>)}</details>}
    </Section>}
    <div className="columns">
      <Stack>
        {team&&<Section title="项目消息" compact><Entries items={model.within('messages',project?.id).reverse()}/></Section>}
        {!!delegations.length&&<Section title="委派关系" compact>{delegations.map(d=><Entry key={d.id} item={d}
          heading={model.name('tasks',d.data.parent_task_id)+' → '+model.name('tasks',d.data.child_task_id)} note={'后继 · '+model.name('tasks',d.data.resume_task_id)}/>)}</Section>}
        {mission&&<MissionProgress/>}
      </Stack>
      <Stack>
        <Section title="空间目录" compact><Entries items={model.all('spaces')}/></Section>
        <Section title="目标" compact><Entries items={model.all('missions')}/></Section>
        <Section title="项目" compact><Entries items={model.all('projects')}/></Section>
      </Stack>
    </div>
  </>
}

export function Agents(){
  const {model,project,open,inspect}=useApp()
  const agents=model.all('agents').filter(a=>a.data.home_project_id===project?.id)
  return <>
    <Heading name="智能体" note="角色、模型与授权各自独立。配置变化保留历史版本。">
      <Button disabled={!project} tone="primary" onClick={()=>open('新建智能体',<AgentForm/>,true)}><Plus/>新建智能体</Button></Heading>
    {model.control?.data.m4&&<Directory/>}
    {!agents.length&&<Empty>创建项目后，可为项目添加长期或临时身份。</Empty>}
    <div className="agent-grid">{agents.map(a=>{
      const spec=model.find('agent_specs',a.data.current_spec_id)?.data.spec
      return <button className="agent" key={a.id} onClick={()=>inspect(a)}>
        <div className="split"><span className="avatar">{a.data.name[0]}</span><Pill state={a.data.state}/></div>
        <div><h3>{a.data.name}</h3><small>{spec?.role} · {model.name('capabilities',spec?.runtime_id)}</small></div>
        <p>{spec?.objective}</p>
        <div className="split"><small>{a.data.parent_id?'派生自 '+model.name('agents',a.data.parent_id):'根身份'}</small><ChevronRight/></div>
      </button>
    })}</div>
    <Section title="模板与规格历史" compact><Entries items={[...model.all('templates'),...model.all('agent_specs').filter(s=>agents.some(a=>a.id===s.data.agent_id))]}/></Section>
  </>
}

import {PortfolioPanel} from './Portfolio'
export function Runs(){
  const {model,project}=useApp()
  const {runs,history,reviews,materials,ids,runIds}=useProject()
  const groups:Record<string,Resource[]>={'任务':history,'执行':runs,'评审':reviews,'产物':materials,
    '决策':model.all('decisions').filter(x=>ids.has(x.data.task_id)), '费用':model.all('reservations').filter(x=>runIds.has(x.data.run_id))}
  const [tab,setTab]=useState('任务')
  const [search,setSearch]=useState('')
  const items=groups[tab].filter(x=>(title(x)+x.id+label(resourceState(x))).toLowerCase().includes(search.trim().toLowerCase()))
  return <>
    <Heading name="运行" note={project?.data.name??'请选择项目'}><EditGraph/></Heading>
    {model.control?.data.m4&&<PortfolioPanel/>}
    {model.control?.data.phase==='M3'&&<Operations/>}
    <Section title="执行记录" compact action={<input className="filter" type="search" aria-label="筛选执行记录" placeholder="按名称、状态或 ID 筛选" value={search} onChange={e=>setSearch(e.target.value)}/>}>
      <Tabs tabs={Object.keys(groups)} active={tab} onChange={v=>{setTab(v);setSearch('')}}/>
      {!items.length?<Empty>没有符合条件的记录</Empty>:items.reverse().map(item=>{
        if(item.kind==='tasks')return <Entry key={item.id} item={item} note={
          `优先级 ${item.data.priority} · ${item.data.execution_rounds} 轮 · ${item.data.blocked_reason||model.name('agents',item.data.assigned_agent_id)}`}/>
        if(item.kind==='runs')return <Entry key={item.id} item={item} heading={model.name('tasks',item.data.task_id)}
          note={`${title(item)} · ${model.name('agents',item.data.agent_id)} · 租约 ${date(item.data.lease_until)}`}
          extra={<Pill state={item.data.state}>{item.data.state==='succeeded'?'执行已返回':label(item.data.state)}</Pill>}/>
        if(item.kind==='reviews')return <Entry key={item.id} item={item} heading={model.name('tasks',item.data.request.task_id)}
          note={`检查覆盖 ${item.data.checks.length}/${item.data.request.required_checks.length} · 图 r${item.data.request.graph_revision} · 标准 v${item.data.request.criteria_version}`}/>
        return <Entry key={item.id} item={item}/>
      })}
    </Section>
  </>
}

import {ReusePanel} from './Reuse'
export function Knowledge(){
  const {model,project}=useApp()
  const rows=model.within('knowledge',project?.id)
  const versions=model.all('knowledge_versions').filter(v=>model.visibleIn(v,project?.id))
  const [tab,setTab]=useState('全部')
  const visible=versions.filter(v=>tab==='全部'||(tab==='待核验'?v.data.status==='proposed':
    model.find('knowledge',v.data.item_id)?.data.head_accepted_id===v.id))
  const board=model.within('blackboard',project?.id)[0]
  return <>
    <Heading name="知识" note="追踪版本、材料来源和定向分享。"><Upload/></Heading>
    <div className="columns">
      <Stack>
        <Section title="知识版本" compact action={<Tabs tabs={['全部','待核验','已接受']} active={tab} onChange={setTab}/>}>
          {!visible.length?<Empty>导入材料后，知识提议会显示在此处。</Empty>:visible.reverse().map(v=>
            <Entry key={v.id} item={v} heading={'v'+v.data.revision+' · '+title(v)}
              note={(model.find('knowledge',v.data.item_id)?.data.head_accepted_id===v.id?'当前版本':'版本记录')+' · '+short(v.id)}/>)}
        </Section>
        <Section title="来源与产物" compact><Entries items={model.within('artifacts',project?.id).reverse()}/></Section>
      </Stack>
      <Stack>
        <ReusePanel/>
        <Section title="项目黑板" compact>
          {board?<Entries items={[...board.data.goals,...board.data.blocked,...board.data.accepted,...board.data.artifacts,...board.data.decisions]
            .flatMap(r=>model.resolve(r)??[])
            .filter(r=>r.kind!=='knowledge_versions'||model.visibleIn(r,project?.id))}/>:<Entries items={model.within('tasks',project?.id).filter(r=>r.data.state==='blocked')}/>}
        </Section>
        <Section title="知识条目" compact><Entries items={rows}/></Section>
      </Stack>
    </div>
  </>
}
const integrations = [
  ['模型探测', [['openai','OpenAI'],['deepseek','DeepSeek']]],
  ['宿主与工具', [['codex','Codex CLI'],['claude','Claude Code CLI'],['mcp','MCP']]],
  ['试点验收', [['research','科研复现'],['engineering','隔离工程变更']]],
] as const
const outcomes = {
  available:['可用','ready'], unavailable:['不可用',''], passed:['已通过','pass'], blocked:['已阻塞','blocked'],
}
function IntegrationStatus(){
  const {model,session,workspace}=useApp()
  // Probe expiry can change health without a business event. This only
  // rereads the local projection, never a provider or its credentials.
  useEffect(()=>{
    const refresh=()=>{
      if(!document.hidden&&!document.querySelector('dialog[open]')&&workspace.get().state==='ready')
        void workspace.refresh()
    }
    const timer=window.setInterval(refresh,30000)
    document.addEventListener('visibilitychange',refresh)
    return ()=>{
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange',refresh)
    }
  },[workspace])
  const alerts=model.health?.data.alerts??[]
  const live=model.all('capabilities').filter(c=>c.data.mode==='live')
  return <>
    <div role="region" aria-label="接入与试点" className="columns">
      <Section title="接入与试点" compact action={<span className="mono">#{session.cursor}</span>}>
        {integrations.map(([group,items])=><div key={group}>
          <div className="group-title">{group}</div>
          {items.map(([key,name])=>{
            const prefix='M2|'+key+'|'
            const matching=alerts.filter(a=>a.startsWith(prefix))
            const raw=matching.length===1?matching[0].slice(prefix.length):''
            const valid=Object.hasOwn(outcomes,raw)
            const current=session.state==='ready'&&session.connected&&!model.control?.data.paused
            const state=current&&valid?raw as keyof typeof outcomes:'unavailable'
            const [text,tone]=outcomes[state]
            return <div className="entry" key={key} data-source={key}>
              <div className="entry-body"><strong>{name}</strong>
                {!current?<small>{model.control?.data.paused?'已暂停':'数据陈旧，等待同步'}</small>:!valid&&<small>{matching.length?'记录异常，需重新核验':'暂无记录'}</small>}
              </div>
              <code className="muted">{state}</code><Pill state={tone}>{valid&&current?text:'未知'}</Pill>
            </div>
          })}
        </div>)}
      </Section>
      <Section title="运行边界">
        <Info rows={[
          ['运行阶段',model.control?.data.phase==='M3'?'M3 · 定时与恢复':'M2 · 受控接入'],
          ['调度',model.control?.data.paused?'已暂停':'未暂停'],
          ['动作权限',model.control?.data.live_effects?'外部写入已开启':'外部写入已关闭'],
        ]}/>
        <p>每 30 秒读取一次本机状态。查看页面不会触发探测或调用。</p>
        <small>缺少授权、安装或有效探测记录时，能力显示为不可用。试点验收与能力探测分别记录。</small>
      </Section>
    </div>
    {live.length>0&&<Section title="已登记的真实能力" compact><Entries items={live}/></Section>}
  </>
}
export function Settings(){
  const {model,open}=useApp()
  const m2=['M2','M3'].includes(model.control?.data.phase??'')
  const register=m2?'登记模拟能力':'登记能力'
  const sections: Array<[string, Resource['kind'][], ReactNode?]>=[
    ['审批与核对',['approvals','reconciliations','effects']],
    ['预算与预留',['budgets','reservations'],<Button onClick={()=>open('新增预算',<Budget/>)}><Plus/>新增预算</Button>],
    ['授权',['grants'],<Button onClick={()=>open('新增授权',<Grant/>)}><Plus/>新增授权</Button>],
    ['模拟能力',['capabilities'],<Button onClick={()=>open(register,<Capability/>)}><Plus/>{register}</Button>],
    ['执行器',['workers'],<Button onClick={()=>open('登记执行器',<Worker/>)}><Plus/>登记执行器</Button>],
    ['运行状态',['system','health','outbox']],
  ]
  if(m2)sections.unshift(['接入与试点',[]])
  if(model.control?.data.m4){
    sections.unshift(['模型连接',[]])
    sections.push(['外观',[]])
  }
  const [tab,setTab]=useState(sections[0][0])
  const [name,keys,action]=sections.find(s=>s[0]===tab)??sections[0]
  return <>
    {model.control?.data.phase==='M3'&&!model.control.data.m4&&<Appearance/>}
    <Heading name="设置" note={m2?'真实能力由本机策略控制。模拟配置与真实接入分开管理。':'仅配置本机模拟能力。账户、权限和执行器在各自范围内生效。'}/>
    <Tabs tabs={sections.map(([s])=>s)} active={name} onChange={setTab}/>
    {name==='外观'?<Appearance/>:name==='模型连接'?<Connections/>:name==='接入与试点'?<IntegrationStatus/>:<Section title={name} compact action={action}>
      {keys.map(k=>{
        const items=model.all(k).filter(row=>row.kind!=='capabilities'||row.data.mode==='simulated').reverse()
        return <div key={k}>
          {keys.length>1&&<div className="group-title">{names[k]} · {items.length}</div>}
          <Entries items={items} render={m2&&k==='budgets'?row=><Entry key={row.id} item={row}
            note={row.kind==='budgets'&&row.data.mode==='live'?'真实账户':'模拟账户'}/>:undefined}/>
        </div>
      })}
    </Section>}
  </>
}
