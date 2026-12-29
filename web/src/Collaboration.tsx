
import {useEffect,useState,type CSSProperties,type ReactNode} from 'react'
import {Attention,stateOf,todoFor} from './Portfolio'
import {GitFork,MessagesSquare,ArrowUpRight,BookOpen,ChevronRight,Cpu,FolderKanban,Layers,Maximize2,Minimize2,Pause,Play,Users,Zap} from 'lucide-react'
import type {QueueEntry,Resource,View} from './contract.generated'
import {useApp,Button} from './ui'
import {label,title,type Model} from './model'
import './collaboration.css'

const shades=['#70dfbf','#84b9ff','#b6a1fe','#f0bc7e','#ed99b4']
function index(id:string) { return [...id].reduce((n,c)=>(n*31+c.charCodeAt(0))%65521,0) }
const hue=(id:string)=>shades[index(id)%shades.length]
const tone=(color:string)=>({'--node':color} as CSSProperties)
type Row=View<'projects'>
type Person=View<'identities'>
type Agent=View<'agents'>
type Point={x:number,y:number}

/** Stable geometric portraits carry no authority or online status. */
function Portrait({id}:{id:string}){
  const seed=index(id)
  const n=8+seed%6
  return <svg className="rosette" viewBox="-20 -20 40 40" aria-hidden="true">
    {Array.from({length:n},(_,i)=><ellipse key={i} cy={seed%2===0?-7:-10} rx={3+seed%4} ry={seed%2===0?10:7} transform={`rotate(${360*i/n})`} fill={seed%3?'none':'currentColor'} fillOpacity=".36"/>)}
    <circle r={2+seed%3} fill="currentColor"/>
  </svg>
}

function layout(model:Model,projects:Row[],expanded:boolean){
  const people=model.directory,chief=people.find(p=>p.data.coordinator)
  const spaces=model.all('spaces')
  const delegated=new Set(model.all('intakes').filter(i=>i.data.state==='applied'&&i.data.identity_id===chief?.id)
    .map(i=>i.data.project_id))
  const bySpace=new Map<string,Row[]>()
  for(const p of projects){
    const id=model.find('missions',p.data.mission_id)?.data.space_id??''
    bySpace.set(id,[...bySpace.get(id)??[],p])
  }
  const members=model.all('agents')
  const tags=(p:Row,agents:Agent[])=>{
    const skills=new Set(agents.flatMap(a=>model.find('agent_specs',a.data.current_spec_id)?.data.spec.skill_ids??[]))
    return [...model.within('knowledge',p.id),...model.all('capabilities').filter(c=>skills.has(c.id))]
  }
  const groups=[...bySpace].map(([id,list])=>({
    space:model.find('spaces',id),
    rows:list.map(p=>{
      const agents=members.filter(a=>a.data.home_project_id===p.id)
      const marks=tags(p,agents)
      const size=Math.max(122,agents.length*83,marks.length*48)
      return {p,agents,marks,size}
    })
  }))
  const cols=[
    ...(chief?['总协调者']:[]),...(spaces.length?['空间 · 负责人']:[]),'项目',
    ...(groups.some(g=>g.rows.some(r=>r.agents.length))?['团队成员']:[]),
    ...(groups.some(g=>g.rows.some(r=>r.marks.length))?['知识 / 技能']:[]),
  ]
  const col=(name:string)=>cols.length===5?[76,248,481,708,905][cols.indexOf(name)]:1000*(cols.indexOf(name)+.5)/cols.length
  const spaceHeight=(g:typeof groups[number])=>g.rows.reduce((n,r)=>n+r.size,0)
  const sum=groups.reduce((n,g)=>n+spaceHeight(g),0)
  const height=Math.max(expanded?620:388,sum)
  const scale=height/sum
  const nodes:{item:Resource,at:Point,project?:Row,caption:string,person?:Person}[]=[]
  const edges:{a:Point,b:Point,color:string,dash:boolean,project?:Row}[]=[]
  const edge=(a:Point,b:Point,color:string,project?:Row,dash=false)=>edges.push({a,b,color,project,dash})
  const center={x:col('总协调者'),y:height/2}
  if(chief)nodes.push({item:chief,at:center,caption:model.name('identities',chief.id),person:chief})
  let top=0
  for(const group of groups){
    const space=group.space
    const anchor={x:col('空间 · 负责人'),y:top+spaceHeight(group)*scale/2}
    if(space){
      const person=model.find('identities',space.data.contact_id)
      const caption=space.data.name+(person?' · '+model.name('identities',person.id):'')
      nodes.push({item:space,at:anchor,caption,person})
      if(chief&&(chief.id===space.data.contact_id||group.rows.some(({p})=>delegated.has(p.id))))edge(center,anchor,hue(space.id))
    }
    for(const {p,agents,marks,size} of group.rows){
      const project={x:col('项目'),y:top+size*scale/2}
      nodes.push({item:p,at:project,project:p,caption:p.data.name})
      if(space)edge(anchor,project,hue(p.id),p)
      const agentPoints=new Map<string,Point>()
      agents.forEach((a,i)=>{
        const at={x:col('团队成员'),y:top+size*scale*(i+.5)/agents.length}
        const link=model.all('participations').find(x=>x.data.agent_id===a.id&&x.data.state==='active'&&x.data.project_id===p.id)
        const person=model.find('identities',link?.data.identity_id)
        nodes.push({item:a,at,project:p,person,caption:person?model.name('identities',person.id):a.data.name})
        agentPoints.set(a.id,at)
        edge(project,at,hue(p.id),p)
      })
      marks.forEach((m,i)=>{
        const at={x:col('知识 / 技能'),y:top+size*scale*(i+.5)/marks.length}
        const caption=m.kind==='knowledge'?'知识 · '+(m.data.accepted_revision?'v'+m.data.accepted_revision:'待核')+' · '+m.id.slice(0,4):title(m)
        nodes.push({item:m,at,project:p,caption})
        const owners=agents.filter(a=>m.kind==='knowledge'?a.id===m.data.owner_agent_id:
          model.find('agent_specs',a.data.current_spec_id)?.data.spec.skill_ids.includes(m.id))
        for(const a of owners)edge(agentPoints.get(a.id)!,at,hue(p.id),p,true)
        if(!owners.length)edge(project,at,hue(p.id),p,true)
      })
      top+=size*scale
    }
  }
  return {height,cols,col,nodes,edges}
}

function Network({projects,expanded}:{projects:Row[],expanded:boolean}){
  const {model,focus,inspect}=useApp()
  const {height,cols,col,nodes,edges}=layout(model,projects,expanded)
  const [active,setActive]=useState<string>()
  const pick=(item:Resource)=>{
    if(item.kind==='projects')focus(item.id)
    inspect(item)
  }
  return <div className="network-scroll" tabIndex={0} role="region" aria-label="协作关系，使用方向键平移">
    <div className="network-plan" style={{minWidth:Math.max(600,cols.length*175),height:height+58}}>
      {cols.map(k=><span key={k} className="column-caption" style={{left:col(k)/10+'%'}}>{k}</span>)}
      <svg className="network-wires" aria-hidden="true" viewBox={`0 0 1000 ${height}`} preserveAspectRatio="none">
        {edges.map(({a,b,color,dash,project},i)=>{
          const x=(a.x+b.x)/2
          return <path key={i} d={`M${a.x} ${a.y} C${x} ${a.y},${x} ${b.y},${b.x} ${b.y}`} stroke={color} vectorEffect="non-scaling-stroke"
            strokeDasharray={dash?'2 5':undefined} className={project&&active===project.id?'highlight':undefined}/>
        })}
      </svg>
      {nodes.map(({item:r,at,caption,project:p,person},i)=>{
        const color=hue(p?.id??r.id)
        const where={left:at.x/10+'%',top:at.y+39,...tone(r.kind==='identities'?shades[0]:color)}
        const mark=r.kind==='knowledge'||r.kind==='capabilities'
        const current=r.kind==='agents'&&r.data.busy
        const descriptor=r.kind==='projects'?'项目':r.kind==='spaces'?'空间':r.kind==='agents'?'执行身份':r.kind==='identities'?'总协调者':mark?'条目':'成员'
        const name=descriptor+' · '+caption+(r.kind==='agents'?' · '+r.data.name+' · '+(current?'执行中':label(r.data.state)):'')
        const on=()=>setActive(p?.id),off=()=>setActive(undefined)
        return <button key={(p?.id??'')+r.id+i} style={where} className={'net-node '+r.kind+(current?' working':'')}
          title={name} aria-label={name} onClick={()=>pick(r.kind==='spaces'&&person?person:r)}
          onFocus={on} onBlur={off} onMouseEnter={on} onMouseLeave={off}>
          {r.kind==='projects'?<><span><FolderKanban/>{r.data.state==='active'?'进行中':label(r.data.state)}<ChevronRight/></span><b>{caption}</b></>:
          mark?<>{r.kind==='knowledge'?<BookOpen/>:<Zap/>}<span>{caption}</span></>:
          <><span className="net-orb">{r.kind==='spaces'&&!person?<Layers/>:<Portrait id={person?.id??r.id}/>}</span>
            <span className="node-caption">{caption}</span></>}
        </button>
      })}
    </div>
  </div>
}

function FirstContacts(){
  const {model,inspect}=useApp()
  const people=[...model.directory].sort((a,b)=>Number(b.data.coordinator)-Number(a.data.coordinator))
  return <div className="first-network">
    {people.length?<div className="first-orbits">{people.slice(0,7).map(p=>
      <button key={p.id} title={p.data.role} style={tone(p.data.coordinator?shades[0]:hue(p.id))}
        className={p.data.coordinator?'chief':''} onClick={()=>inspect(p)} aria-label={'打开身份卡 · '+model.name('identities',p.id)}>
        <span className="net-orb"><Portrait id={p.id}/></span><b>{model.name('identities',p.id)}</b><small>{p.data.coordinator?'总协调者':p.data.role}</small>
      </button>)}</div>:<span className="net-orb empty-orbit" style={tone(shades[0])}><Portrait id="closure"/></span>}
    <h2>{people.length?'准备接收第一份委托':'从一个目标开始'}</h2>
    <p className="muted">{people.length?'点击身份卡对话，或选择新建委托。立项后可在这里查看跨项目协作。':'你可以手工拟案，或先创建智能体与它对话。批准方案后，这里会显示项目和团队。'}</p>
  </div>
}

function Monitor({projects}:{projects:Row[]}){
  const {model,go,session}=useApp()
  const open=projects.filter(p=>p.data.state==='active')
  const active=new Set(model.all('runs').filter(r=>r.data.state==='running'&&r.data.agent_id).map(r=>{
    const link=model.all('participations').find(p=>p.data.agent_id===r.data.agent_id&&p.data.state==='active')
    return session.portfolio?.queue.find(t=>t.task_id===r.data.task_id)?.identity_id??link?.data.identity_id??r.data.agent_id!
  }))
  const day=new Date().toDateString()
  const turns=model.all('turns').filter(t=>t.data.dispatched&&new Date(t.data.started_at).toDateString()===day)
  const known=turns.filter(t=>t.data.input_tokens!==null&&t.data.output_tokens!==null)
  const total=known.reduce((n,t)=>n+t.data.input_tokens!+t.data.output_tokens!,0)
  return <section className="net-summary">
    <div className="split"><h2>运行监控</h2><button className="link" onClick={()=>go('运行')}>查看运行面板<ArrowUpRight/></button></div>
    <div className="network-metrics">
      <button onClick={()=>go('空间')}><span><FolderKanban/>进行中项目<ArrowUpRight/></span><b>{open.length}</b>
        <span className="color-bars">{open.map(p=><i key={p.id} style={{background:hue(p.id)}}/>)}</span><small>全部 {projects.length} 个项目</small></button>
      <button onClick={()=>go('设置')}><span><Cpu/>今日网关 Token<ArrowUpRight/></span>
        <b>{!known.length&&turns.length?'未计量':total.toLocaleString()}</b><small>本地时间 · {turns.length} 次调用{turns.length>known.length?' · '+(turns.length-known.length)+' 次用量未知':''}</small></button>
      <button onClick={()=>go('智能体')}><span><Users/>执行中 Agent<ArrowUpRight/></span><b>{active.size}</b>
        {active.size?<span className="orb-list">{[...active].slice(0,12).map(id=><i key={id} style={tone(hue(id))}><Portrait id={id}/></i>)}</span>:<small>当前没有执行中任务</small>}</button>
    </div>
  </section>
}

export function Collaboration({actions}:{actions?:ReactNode}){
  const {model,session}=useApp()
  const [structure,arrange]=useState(false)
  const live=new Set(model.all('applications').filter(a=>a.data.delivery_state&&
    !['accepted','stopped'].includes(a.data.delivery_state)).flatMap(a=>a.data.task_ids))
  const queue=session.portfolio?.queue.filter(r=>r.identity_id&&live.has(r.task_id))??[]
  const flow=queue.length>0&&!structure
  const projects=model.all('projects').slice().sort((a,b)=>Number(b.data.state==='active')-Number(a.data.state==='active'))
  const [still,setStill]=useState(()=>matchMedia('(prefers-reduced-motion: reduce)').matches)
  const [expanded,setExpanded]=useState(false)
  useEffect(()=>{
    if(!expanded)return
    const close=(e:KeyboardEvent)=>{if(e.key==='Escape')setExpanded(false)}
    window.addEventListener('keydown',close)
    return ()=>window.removeEventListener('keydown',close)
  },[expanded])
  return <div className="cooperation">
    <section className={'collaboration'+(still?' still':'')+(expanded?' expanded':'')} aria-label="全局协作图">
      <header className="net-tools">
        <div className="actions">{actions}</div>
        <div className="actions">
          {queue.length>0&&<div className="plan-routes" role="group" aria-label="画布视角">
            <button type="button" aria-pressed={flow} onClick={()=>arrange(false)}>执行协作</button>
            <button type="button" aria-pressed={!flow} onClick={()=>arrange(true)}>组织关系</button></div>}
          {projects.length>0&&<Button tone="icon" aria-label={still?'播放关系动画':'暂停关系动画'} onClick={()=>setStill(!still)}>{still?<Play/>:<Pause/>}</Button>}
          <Button tone="icon" aria-label={expanded?'还原画布':'展开画布'} onClick={()=>setExpanded(!expanded)}>{expanded?<Minimize2/>:<Maximize2/>}</Button>
        </div>
      </header>
      <Attention/>
      {flow?<Flow queue={queue} expanded={expanded}/>:projects.length?<Network projects={projects} expanded={expanded}/>:<FirstContacts/>}
      {flow?<div className="net-key"><small>实线 · 项目与分工</small><small>虚线 · 等待放行或资源</small>
        <small>箭头 · 前置任务指向后续任务</small></div>:!!projects.length&&<div className="net-key"><small>实线 · 接收委托、空间归属与执行成员</small><small>虚线 · 知识归属或规格技能</small></div>}
    </section>
    <Monitor projects={projects}/>
  </div>
}

function Flow({queue,expanded}:{queue:QueueEntry[],expanded:boolean}){
  const {model,inspect,focus,session}=useApp()
  const p=session.portfolio!
  const groups=[...new Set(queue.map(q=>q.project_id))]
  const rows=groups.flatMap(id=>queue.filter(q=>q.project_id===id))
  const team=[...new Set(rows.map(q=>q.identity_id).filter((id):id is string=>!!id))]
  const sharedBy=(id:string)=>new Set(rows.filter(q=>q.identity_id===id).map(q=>q.project_id)).size
  const h=Math.max(expanded?520:295,rows.length*100)
  const rowY=(i:number)=>h*(i+.5)/rows.length
  const memberY=(id:string)=>h*(team.indexOf(id)+.5)/team.length
  const projectY=(id:string)=>{
    const ids=rows.flatMap((r,i)=>r.project_id===id?[i]:[])
    return (rowY(ids[0])+rowY(ids[ids.length-1]))/2
  }
  const color=(id:string)=>shades[groups.indexOf(id)%shades.length]
  const path=(x:number,y:number,x1:number,y1:number)=>'M'+x+' '+y+' C'+(x+x1)/2+' '+y+','+(x+x1)/2+' '+y1+','+x1+' '+y1
  const [hover,mark]=useState<string>()
  const handlers=(id:string)=>({onMouseEnter:()=>mark(id),onMouseLeave:()=>mark(undefined),onFocus:()=>mark(id),onBlur:()=>mark(undefined)})
  const openProject=(id:string)=>{focus(id);inspect(model.find('projects',id))}
  const item=(q:QueueEntry)=>{
    const label=stateOf(model,q)
    const held=model.find('mandates',q.project_id)?.data.hold
    const waits=q.blocked_by.map(k=>model.find('tasks',k)).filter((t):t is View<'tasks'>=>!!t)
    const other=waits.find(t=>t.data.project_id!==q.project_id)
    const reason=other?'等待 '+model.name('projects',other.data.project_id):held&&q.state==='ready'?'等你批准时序':
      waits.length?'等待 '+title(waits[0]):q.why[0]||'已分配'
    return <button type="button" className="pf-job" data-state={q.state} onClick={()=>inspect(model.find('tasks',q.task_id))}
        aria-label={model.name('projects',q.project_id)+' · '+model.name('tasks',q.task_id)+' · '+label+' · '+reason}
        {...handlers(q.task_id)}>
      <span><i/>{label}<small>{q.message_ids.length>0&&<MessagesSquare size={13}/>}{q.delegation_ids.length>0&&<GitFork size={13}/>}</small></span>
      <b>{model.name('tasks',q.task_id)}</b><small>{reason}</small>
    </button>
  }
  return <div className="pf-map">
    <div className="network-scroll pf-graph" role="region" tabIndex={0} aria-label="执行关系，使用方向键平移">
      <div className="network-plan" style={{height:h+58}}>
        <span className="column-caption" style={{left:'15%'}}>项目 · 主责</span>
        <span className="column-caption" style={{left:'44%'}}>执行成员</span>
        <span className="column-caption" style={{left:'75%'}}>任务 · 当前状态</span>
        <svg className="network-wires" viewBox={'0 0 1000 '+h} preserveAspectRatio="none" aria-hidden="true">
          <defs><marker id="pf-edge" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse"
            markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path fill="#b5c7e0" stroke="none" d="M0 0L10 5L0 10Z"/></marker></defs>
          {rows.map((r,i)=>{
            const person=memberY(r.identity_id!)
            const locked=r.blocked_by.length>0||stateOf(model,r)==='待放行'
            const intensity=!hover||[r.task_id,r.project_id,r.identity_id].includes(hover)||r.depends_on.includes(hover)
            return <g key={r.task_id} opacity={intensity?1:.23} stroke={color(r.project_id)} strokeWidth={intensity&&hover?2:1.2}>
              {!rows.slice(0,i).some(x=>x.project_id===r.project_id&&x.identity_id===r.identity_id)&&
                <path d={path(150,projectY(r.project_id),440,person)} vectorEffect="non-scaling-stroke"/>}
              <path d={path(440,person,750,rowY(i))} vectorEffect="non-scaling-stroke" strokeDasharray={locked?'4 5':undefined}/>
              {r.depends_on.map((n,j)=>{
                const from=rows.findIndex(x=>x.task_id===n)
                const bend=Math.min(995,931+j*19)
                return from>=0?<path key={n} markerEnd="url(#pf-edge)" stroke="#b5c7e0"
                  d={'M875 '+rowY(from)+' C'+bend+' '+rowY(from)+','+bend+' '+rowY(i)+',875 '+rowY(i)}/>:null
              })}
            </g>
          })}
        </svg>
        {groups.map(id=>{
          const lead=model.find('mandates',id)?.data.lead_id
          const count=todoFor(model,p,id).length
          return <button className="net-node projects" key={id} style={{left:'15%',top:projectY(id)+39,...tone(color(id))}}
            onClick={()=>openProject(id)} {...handlers(id)} aria-label={'项目 · '+model.name('projects',id)}>
            <span><FolderKanban/>待办 {count}<ChevronRight/></span><b>{model.name('projects',id)}</b>
            <small>{lead?'主责 '+model.name('identities',lead):'未指派主责'}</small>
          </button>
        })}
        {team.map(id=>{
          const tasks=rows.filter(r=>r.identity_id===id)
          const shared=sharedBy(id)
          const working=tasks.some(q=>q.state==='running')
          return <button key={id} className={'net-node identities'+(working?' working':'')} {...handlers(id)}
            style={{left:'44%',top:memberY(id)+39,...tone(shared>1?shades[3]:color(tasks[0].project_id))}}
            onClick={()=>inspect(model.find('identities',id))}>
            <span className="net-orb"><Portrait id={id}/></span><span className="node-caption">{model.name('identities',id)}
              {shared>1&&<small>{shared} 个项目共享</small>}</span>
          </button>
        })}
        {rows.map((r,i)=><div key={r.task_id} className="pf-at" style={{top:rowY(i)+39,...tone(color(r.project_id))}}>{item(r)}</div>)}
      </div>
    </div>
    <div className="pf-mobile">{groups.map(id=><div key={id} style={tone(color(id))}>
      <button className="pf-project" onClick={()=>openProject(id)}><FolderKanban size={16}/>{model.name('projects',id)}<ChevronRight size={14}/></button>
      {rows.filter(r=>r.project_id===id).map(r=><div className="pf-row" key={r.task_id}>
        <button className="pf-member" style={sharedBy(r.identity_id!)>1?tone(shades[3]):undefined} onClick={()=>inspect(model.find('identities',r.identity_id))}>
          <span className="net-orb"><Portrait id={r.identity_id!}/></span>{model.name('identities',r.identity_id)}
          {sharedBy(r.identity_id!)>1&&<small>跨项目共享</small>}
        </button>{item(r)}
      </div>)}
    </div>)}</div>
  </div>
}
