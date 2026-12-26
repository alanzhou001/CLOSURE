import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Background, Controls, MarkerType, Position, ReactFlow, type ReactFlowInstance, type Edge, type Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { ArrowRight, Plus, Trash2, Wand2 } from 'lucide-react'
import type { GraphView, Mapping, MaterialRef, NodeRef, TaskSpec, View } from './contract.generated'
import { ActionForm, Button, Empty, Field, Fields, Options, Pill, str, useApp } from './ui'
import { date, label, type Model, localDate, short, title, utc } from './model'

export type Vertex = { id:string, title:string, note:string, state?:string, meta?:string[], hint?:string }
type Link = { source:string, target:string, kind?:string }
type Task = View<'tasks'>
export function Diagram({ items, links, select, connect }: {
  items:Vertex[], links:Link[], select?:(id:string)=>void, connect?:(source:string,target:string)=>void
}) {
  const flowId = useId()
  const box=useRef<HTMLDivElement>(null)
  const [flow,setFlow]=useState<ReactFlowInstance>()
  useEffect(()=>{
    if(!box.current||!flow)return
    let frame=0
    const resize=new ResizeObserver(()=>{
      cancelAnimationFrame(frame)
      frame=requestAnimationFrame(()=>void flow.fitView({maxZoom:1,padding:.13}))
    })
    resize.observe(box.current)
    return ()=>{resize.disconnect();cancelAnimationFrame(frame)}
  },[flow])
  const { nodes, edges } = useMemo(() => {
    const rank = new Map<string,number>()
    const incoming = new Map(items.map(x=>[x.id,links.filter(e=>e.target===x.id && !e.kind?.includes('消息')).map(e=>e.source)]))
    // Cycles in the local draft stay visible to the user before validation.
    for (let i=0;i<items.length;i++) {
      let changed=false
      for(const item of items) {
        if (rank.has(item.id)) continue
        const prev=incoming.get(item.id)!
        if (prev.every(id=>rank.has(id))) {
          rank.set(item.id, prev.length ? 1+Math.max(...prev.map(id=>rank.get(id)!)) : 0)
          changed=true
        }
      }
      if(!changed)break
    }
    const used = new Map<number,number>()
    const totals = new Map<number,number>()
    for (const item of items) {
      const col=rank.get(item.id)??0
      totals.set(col,(totals.get(col)??0)+1)
    }
    const tall=items.some(x=>x.meta?.length)
    const height=tall?122:82,width=tall?234:202
    const nodes:Node[]=items.map(item=>{
      const col=rank.get(item.id) ?? 0
      const row=used.get(col) ?? 0
      used.set(col,row+1)
      return {
        id:item.id, type:'default', width, height, sourcePosition:Position.Right, targetPosition:Position.Left,
        // Supply handles before ResizeObserver measures the node. An SSE
        // refresh can otherwise momentarily remove every edge after a commit.
        handles:[
          {type:'source',position:Position.Right,x:width-4.5,y:height/2-4.5,width:9,height:9},
          {type:'target',position:Position.Left,x:-4.5,y:height/2-4.5,width:9,height:9},
        ],
        position:{ x:col*(width+96),y:(row-((totals.get(col)??1)-1)/2)*(height+28) },
        ariaLabel:[item.title,item.note,...item.meta??[]].join(' · '),
        data:{label:<div className="node-body" title={item.hint??item.title}>
          <div><small>{item.note}</small>{item.state&&<Pill state={item.state}/>}</div>
          <strong>{item.title}</strong>
          {item.meta?.map((line,i)=><small key={i}>{line}</small>)}
        </div>},
      }
    })
    const edges:Edge[]=links.map(({source,target,kind},n)=>({
      id:`link-${n}`, source,target, type:'smoothstep',label:kind,
      markerEnd:{type:MarkerType.ArrowClosed,color:kind?'#5072b0':'#448676'},
      style:{stroke:kind?'#5072b0':'#448676',strokeWidth:1.6,strokeDasharray:kind?'5 3':undefined},
    }))
    return {nodes,edges}
  },[items,links])
  if(!items.length)return <Empty>添加第一个节点后即可查看关系图</Empty>
  return <div ref={box} className="diagram">
    <ReactFlow id={flowId} onInit={setFlow} key={nodes.map(n=>n.id).join()} fitView fitViewOptions={{maxZoom:1,padding:.18}}
      aria-label="关系图" nodes={nodes} edges={edges} nodesDraggable={false} nodesConnectable={!!connect}
      minZoom={.12} maxZoom={1.5} onConnect={({source,target})=>connect?.(source,target)}
      onNodeClick={(_,n)=>select?.(n.id)} deleteKeyCode={null}>
      <Background gap={18} size={1.1} color="#c8d4d0"/>
      <Controls showInteractive={false}/>
    </ReactFlow>
  </div>
}

export function taskVertex(t: Task): Vertex {
  return {id:t.id,title:t.data.objective,note:`P${t.data.priority} · ${t.data.execution_rounds} 轮`,state:t.data.stale?'stale':t.data.state}
}
export function detailedVertex(task:Task,m:Model):Vertex{
  const runs=m.all('runs').filter(x=>x.data.task_id===task.id)
  const run=runs.at(-1)?.data
  const review=m.all('reviews').filter(x=>x.data.request.task_id===task.id).at(-1)?.data
  const agent=m.find('agents',run?.agent_id??task.data.assigned_agent_id)
  const spec=m.find('agent_specs',run?.spec_id??agent?.data.current_spec_id)?.data.spec
  const rt=run?.runtime_id??spec?.runtime_id
  const modelID=run?.model_id??task.data.model_override_id??spec?.model_id
  const execution=rt?m.name('capabilities',rt)+' · '+(modelID?m.name('capabilities',modelID):'无模型'):'待选择执行者'
  const cost=m.all('decisions').find(x=>x.id===task.data.decision_id)?.data.estimate.map(x=>x.amount+' '+x.unit).join(' · ')
  const verify=task.data.stale?'已失效':review?label(review.status)+' '+review.checks.length+'/'+review.request.required_checks.length:'待核验'
  const marker=task.data.blocked_reason||(run?.state==='running'?'租约至 '+date(run.lease_until):cost?'上限 '+cost:'暂无估算')
  const meta=[execution,verify+' · '+marker]
  return {...taskVertex(task),meta,hint:[task.data.objective,...meta].join('\n')}
}
export const linksOf=(graph?:GraphView):Link[]=>graph?.edges.map(e=>({source:e.from_task_id,target:e.to_task_id})) ?? []
const same=(a:Link,b:Link)=>a.source===b.source && a.target===b.target
const asRef=(id:string):NodeRef=>id.startsWith('new:') ? {client_ref:id.slice(4)} : {task_id:id}
const asEdge=(e:Link)=>({from:asRef(e.source),to:asRef(e.target)})
type Draft = {spec:TaskSpec, identity:string}
const newSpec=(key:string):TaskSpec=>({
  client_ref:key,objective:'',criteria:[''],priority:50,deadline:null,max_attempts:2,iteration:0,
  supersedes_id:null,assigned_agent_id:null,model_override_id:null,required_inputs:[],required_tool_ids:[],
  new_input_confirmed:false,
})
const toggle=(values:string[],value:string)=>values.includes(value)?values.filter(x=>x!==value):[...values,value]

export function GraphEditor({project, mission, graph}:{
  project:View<'projects'>, mission:View<'missions'>, graph?:GraphView
}) {
  const {model,close,inspect,workspace}=useApp()
  const current = (graph?.nodes ?? []).flatMap(id=>model.find('tasks',id) ?? [])
  const previous=linksOf(graph)
  const [removed,setRemoved]=useState<string[]>([])
  const [drafts,setDrafts]=useState<Draft[]>([])
  const [links,setLinks]=useState<Link[]>(previous)
  const [source,setSource]=useState('')
  const [target,setTarget]=useState('')
  const start=Object.fromEntries((graph?.mappings??[]).map(m=>[m.criterion_key,m.targets.map(t=>t.task_id)]))
  const [targets,setTargets]=useState<Record<string,string[]>>(start)
  const [release,setRelease]=useState<string[]>([])
  const agents=model.all('agents').filter(x=>x.data.home_project_id===project.id && x.data.state==='ready')
  const models=model.all('capabilities').filter(x=>x.data.kind==='model' && x.data.enabled)
  const tools=model.all('capabilities').filter(x=>x.data.kind==='tool' && x.data.enabled)
  const sources = model.all('knowledge_versions').filter(x=>{
    const item=model.find('knowledge',x.data.item_id)
    return x.data.status==='accepted' && (
      item?.data.head_accepted_id===x.id && (item.data.project_id===project.id||item.data.visibility==='global') ||
      x.data.shares.some(s=>!s.revoked_at && s.target_project_id===project.id && (!s.expires_at || Date.parse(s.expires_at)>Date.now())))
  })
  const artifacts=model.within('artifacts',project.id).filter(x=>x.data.available && !x.data.stale)
  const materials = [...sources,...artifacts]
  const material=(id:string):MaterialRef=>{
    const x=materials.find(r=>r.id===id)
    if(!x)throw new Error('请重新选择仍有读取权的输入。')
    return {kind:x.kind==='artifacts'?'artifact':'knowledge_version',id:x.id,version:x.version}
  }
  const [input,setInput]=useState(sources.at(-1)?.id ?? '')
  const nodes:Vertex[]=[
    ...current.filter(t=>!removed.includes(t.id)).map(taskVertex),
    ...drafts.map(({spec,identity})=>({id:identity,title:spec.objective || '未命名',note:spec.client_ref+' · 草稿'})),
  ]
  const nodeName=(id:string)=>nodes.find(n=>n.id===id)?.title??short(id)
  const connect=(a:string,b:string)=>{
    if(a&&b&&!links.some(x=>same(x,{source:a,target:b})))setLinks([...links,{source:a,target:b}])
  }
  const edit=(i:number, patch:Partial<TaskSpec>)=>setDrafts(drafts.map((d,j)=>i===j?{...d,spec:{...d.spec,...patch}}:d))
  const drop=(id:string, replacement?:string)=>{
    const replace=(x:string)=>x===id?(replacement??''):x
    setLinks(links.map(e=>({source:replace(e.source),target:replace(e.target)})).filter(e=>e.source&&e.target))
    setTargets(Object.fromEntries(Object.entries(targets).map(([k,ids])=>[k,ids.map(replace).filter(Boolean)])))
    setSource(replace(source))
    setTarget(replace(target))
  }
  const append=(task?:Task)=>{
    let i=1
    while(drafts.some(d=>d.spec.client_ref==='t'+i))i++
    const spec=newSpec('t'+i)
    const identity='new:'+spec.client_ref
    if(task){
      const d=task.data
      Object.assign(spec,{objective:d.objective,criteria:d.criteria,supersedes_id:task.id,
        priority:d.priority,deadline:d.deadline,assigned_agent_id:d.assigned_agent_id,model_override_id:d.model_override_id,
        required_tool_ids:d.required_tool_ids,required_inputs:d.required_inputs.filter(r=>materials.some(m=>m.id===r.id))})
      setRemoved([...removed,task.id])
      drop(task.id,identity)
    }
    setDrafts([...drafts,{identity,spec}])
  }
  const keys=mission.data.acceptance.map(x=>x.key)
  const eligible=keys.includes('calculation') && keys.includes('traceability') &&
    (current.length===0 || current.length===2 && start.calculation?.length===1 && start.traceability?.length===1)
  function preset(){
    const parts=[['A','calculation','计算样本均值','计算正确'],['B','traceability','生成可追溯报告','报告可追溯']]
    setRemoved(current.map(t=>t.id))
    setDrafts(parts.map(([ref,key,name,criterion])=>({
      identity:'new:'+ref, spec:{
        ...newSpec(ref),objective:name,criteria:[criterion],assigned_agent_id:agents[0]?.id??null,
        supersedes_id:start[key]?.[0]??null,required_inputs:ref==='A'?[material(input)]:[],
      }})))
    setLinks([{source:'new:A',target:'new:B'}])
    setTargets({calculation:['new:A'],traceability:['new:B']})
    setSource('');setTarget('');setRelease([])
  }
  const responsibilities=mission.data.obligations.filter(o=>o.project_id===project.id && o.status!=='released')
  return <ActionForm preview submit="提交任务图" build={fields=>{
    if(current.length!==(graph?.nodes.length??0))throw new Error('当前图未完整载入。')
    if(!nodes.length && !removed.length)throw new Error('请添加任务。')
    const mappings:Mapping[]=[]
    for (const key of keys) {
      const selected=targets[key]??[]
      if(selected.length || release.includes(key)) mappings.push({criterion_key:key,targets:selected.map(asRef)})
      else if(responsibilities.some(o=>o.criterion_key===key))throw new Error('存在尚未指定任务的责任，请先映射或明确退回。')
    }
    const specs=drafts.map(({spec})=>({...spec,criteria:spec.criteria.map(x=>x.trim()).filter(Boolean)}))
    return {type:'graph.revise',expected_version:project.version,payload:{
      project_id:project.id,base_revision:project.data.graph_revision,criteria_version:mission.data.criteria_version,
      add_tasks:specs,remove_task_ids:removed,
      remove_edges:previous.filter(a=>!links.some(b=>same(a,b))).map(asEdge),
      add_edges:links.filter(a=>!previous.some(b=>same(a,b))).map(asEdge),
      mappings,reason:str(fields,'reason'),
    }}
  }} onDone={receipt=>{close();const first=Object.values(receipt.id_map)[0]; if(first)inspect(workspace.get().data.find(x=>x.kind==='tasks'&&x.id===first))}}>
    <p className="muted">{project.data.name} · 图 r{project.data.graph_revision} · 标准 v{mission.data.criteria_version}。所有修改在预览后一次提交。</p>
    {eligible && <div className="preset">
      <Field name="复现输入"><select value={input} onChange={e=>setInput(e.target.value)}>
        <option value="">请选择已接受知识</option>
        {sources.map(x=><option value={x.id} key={x.id}>v{x.data.revision} · {title(x)} · {short(x.id)}</option>)}
      </select></Field>
      <Button disabled={!input} onClick={preset}><Wand2/>填入 A → B {current.length?'后继':'草稿'}</Button>
    </div>}
    <Diagram items={nodes} links={links} connect={connect}/>
    <div className="split"><h3>任务节点</h3><Button onClick={()=>append()}><Plus/>新增任务</Button></div>
    {current.map(t=><div className="split" key={t.id}>
      <strong>{title(t)}</strong>{removed.includes(t.id)?<Pill state="stale">将移出当前图</Pill>:
      <div className="actions"><Button onClick={()=>append(t)}>建立后继</Button>
        <Button tone="quiet" onClick={()=>{setRemoved([...removed,t.id]);drop(t.id)}}>移除</Button></div>}
    </div>)}
    {drafts.map(({spec:s,identity},i)=><div className="subform" key={identity}>
      <div className="split"><h3>{s.client_ref} · {s.supersedes_id?'后继任务':'新任务'}</h3>
        <Button tone="icon" aria-label={`移除草稿 ${s.client_ref}`} onClick={()=>{
          setDrafts(drafts.filter(d=>d.identity!==identity))
          if(s.supersedes_id)setRemoved(removed.filter(x=>x!==s.supersedes_id))
          drop(identity,s.supersedes_id??undefined)
        }}><Trash2/></Button></div>
      <Fields>
        <Field name="任务名称"><input value={s.objective} required onChange={e=>edit(i,{objective:e.target.value})}/></Field>
        <Field name="本地验收条件（每行一条）"><textarea rows={1} value={s.criteria.join('\n')} required
          onChange={e=>edit(i,{criteria:e.target.value.split('\n')})}/></Field>
        <Field name="执行者"><select value={s.assigned_agent_id??''} onChange={e=>edit(i,{assigned_agent_id:e.target.value||null})}>
          <Options items={agents} placeholder="由系统选择"/></select></Field>
        <Field name="单次模型覆盖"><select value={s.model_override_id??''} onChange={e=>edit(i,{model_override_id:e.target.value||null})}>
          <Options items={models} placeholder="沿用智能体配置"/></select></Field>
        <Field name="优先级"><input type="number" min={0} max={100} value={s.priority}
          onChange={e=>edit(i,{priority:+e.target.value})}/></Field>
        <Field name="执行轮数上限"><input type="number" min={1} max={2} value={s.max_attempts}
          onChange={e=>edit(i,{max_attempts:+e.target.value})}/></Field>
        <Field name="截止时间"><input type="datetime-local" value={localDate(s.deadline)}
          onChange={e=>edit(i,{deadline:utc(e.target.value)})}/></Field>
        <Field name="固定输入（可多选）"><select multiple value={s.required_inputs.map(x=>x.id)} size={3}
          onChange={e=>edit(i,{required_inputs:Array.from(e.target.selectedOptions,o=>material(o.value))})}>
          {materials.map(x=><option key={x.id} value={x.id}>{x.kind==='knowledge_versions'?'知识 v'+x.data.revision:'文件'} · {title(x)} · {short(x.id)}</option>)}
        </select></Field>
        {!!tools.length&&<Field name="必需工具"><select multiple value={s.required_tool_ids}
          onChange={e=>edit(i,{required_tool_ids:Array.from(e.target.selectedOptions,o=>o.value)})}><Options items={tools}/></select></Field>}
      </Fields>
      {s.supersedes_id&&<label className="check"><input type="checkbox" checked={s.new_input_confirmed}
        onChange={e=>edit(i,{new_input_confirmed:e.target.checked})}/>确认 {s.client_ref} 的直接输入或前驱数据已变化，申请新工作单元</label>}
    </div>)}
    <h3>任务依赖</h3>
    <div className="preset">
      <Field name="起点"><select value={source} onChange={e=>setSource(e.target.value)}><option value="">选择任务</option>
        {nodes.map(t=><option key={t.id} value={t.id}>{t.title}</option>)}</select></Field>
      <ArrowRight/>
      <Field name="终点"><select value={target} onChange={e=>setTarget(e.target.value)}><option value="">选择任务</option>
        {nodes.map(t=><option key={t.id} value={t.id}>{t.title}</option>)}</select></Field>
      <Button onClick={()=>connect(source,target)} disabled={!source||!target}>添加依赖</Button>
    </div>
    {links.map(({source:a,target:b},i)=><div key={i} className="split">
      <span>{nodeName(a)} → {nodeName(b)}</span>
      <Button tone="quiet" onClick={()=>setLinks(links.filter((_,j)=>i!==j))}>删除依赖</Button></div>)}
    <h3>验收映射</h3>
    {mission.data.acceptance.map(({key,text})=><fieldset className="mapping" key={key}><legend>{text}</legend>
      {nodes.map(n=><label key={n.id} className="check">
        <input type="checkbox" checked={targets[key]?.includes(n.id)??false} disabled={release.includes(key)}
          onChange={()=>setTargets({...targets,[key]:toggle(targets[key]??[],n.id)})}/>{n.title}
      </label>)}
      {responsibilities.some(o=>o.criterion_key===key)&&<label className="check">
        <input type="checkbox" checked={release.includes(key)} onChange={()=>{
          setRelease(toggle(release,key));setTargets({...targets,[key]:[]})
        }}/>明确退回本项目责任</label>}
    </fieldset>)}
    <Field name="变更原因"><input name="reason" required defaultValue="更新任务依赖与验收映射"/></Field>
  </ActionForm>
}

export function TeamDiagram() {
  const {model,project,inspect}=useApp()
  const teams=model.within('teams',project?.id)
  const agents=model.all('agents').filter(a=>a.data.home_project_id===project?.id || teams.some(t=>t.data.members.some(m=>m.agent_id===a.id&&!m.left_at)))
  const items=[...teams,...agents]
  const links:Link[]=teams.flatMap(t=>t.data.members.filter(m=>!m.left_at)
    .map(m=>({source:t.id,target:m.agent_id,kind:t.data.steward_id===m.agent_id?'负责人':m.role})))
  const ids=new Set(agents.map(a=>a.id))
  for(const a of agents)if(a.data.parent_id&&ids.has(a.data.parent_id))links.push({source:a.data.parent_id,target:a.id,kind:'派生'})
  const vertices:Vertex[]=teams.map(team=>{
    const active=team.data.members.filter(x=>!x.left_at)
    return {id:team.id,title:title(team),note:'团队',state:team.data.state,meta:[
      active.length+' 名成员',team.data.steward_id?'负责人 · '+model.name('agents',team.data.steward_id):'尚未指定负责人',
    ]}
  })
  for(const a of agents){
    const spec=model.find('agent_specs',a.data.current_spec_id)?.data.spec
    const context=spec?model.name('capabilities',spec.runtime_id)+' · '+(spec.model_id?model.name('capabilities',spec.model_id):'无模型'):'规格未载入'
    vertices.push({id:a.id,title:title(a),note:'智能体',state:a.data.state,meta:[
      context,(a.data.busy?'忙碌':'空闲')+' · '+(a.data.expires_at?date(a.data.expires_at)+' 到期':'长期身份'),
    ]})
  }
  const messages=model.within('messages',project?.id)
  const extras=new Map<string,Vertex>()
  const seen=new Set<string>()
  for(const m of messages) {
    const sender=m.data.sender_id
    const recipient=m.data.recipient_id??'channel:'+m.data.channel
    if(!ids.has(sender))extras.set(sender,{id:sender,title:'项目所有者',note:'本地用户'})
    if(m.data.channel)extras.set(recipient,{id:recipient,title:'# '+m.data.channel,note:'项目频道'})
    const key=sender+recipient
    if(!seen.has(key))links.push({source:sender,target:recipient,kind:m.data.channel?'频道消息':'直接消息'})
    seen.add(key)
  }
  return <Diagram items={[...vertices,...extras.values()]} links={links} select={id=>{
    const represented=items.find(i=>i.id===id)
    inspect(represented??messages.find(m=>m.data.sender_id===id||'channel:'+m.data.channel===id))
  }}/>
}
